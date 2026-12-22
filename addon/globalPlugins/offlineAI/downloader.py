# -*- coding: utf-8 -*-
# Universal model downloader for the Offline AI add-on.
# One implementation used by both the LLM window and the Whisper window:
# same save location logic (caller passes the destination), same accessible
# progress dialog (percent, size, speed, elapsed, remaining, cancel).

import os
import json
import time
import threading
import urllib.request
import urllib.error
import re

import wx
import ui
import addonHandler
from logHandler import log

addonHandler.initTranslation()


# Destination files being written right now -> their progress dialog.
_active = {}
_activeLock = threading.Lock()


def _key(dest):
	return os.path.normcase(os.path.abspath(dest))


def cancel_all():
	"""Stop every running download (the partial files are kept)."""
	with _activeLock:
		dialogs = list(_active.values())
	for dlg in dialogs:
		dlg.cancelled = True


def fmtSize(nbytes):
	if nbytes is None or nbytes < 0:
		return "?"
	for unit in ("B", "KB", "MB", "GB"):
		if nbytes < 1024:
			return "%.1f %s" % (nbytes, unit)
		nbytes /= 1024.0
	return "%.1f TB" % nbytes


def fmtTime(sec):
	if sec is None or sec < 0 or sec != sec:
		return "?"
	sec = int(sec)
	if sec >= 3600:
		return "%d:%02d:%02d" % (sec // 3600, (sec % 3600) // 60, sec % 60)
	return "%d:%02d" % (sec // 60, sec % 60)


class DownloadProgressDialog(wx.Dialog):
	"""Accessible progress window: percent, amount, speed, elapsed, remaining,
	and a working Cancel button. The status line is a read-only text field NVDA
	re-reads as it updates."""

	def __init__(self, parent, modelName):
		super(DownloadProgressDialog, self).__init__(
			parent, title=_("Downloading {n}").format(n=modelName))
		self.cancelled = False
		s = wx.BoxSizer(wx.VERTICAL)
		self.gauge = wx.Gauge(self, range=1000, size=(420, 24))
		s.Add(self.gauge, 0, wx.ALL | wx.EXPAND, 10)
		self.status = wx.TextCtrl(
			self, style=wx.TE_READONLY | wx.TE_MULTILINE, size=(420, 90))
		s.Add(self.status, 0, wx.ALL | wx.EXPAND, 10)
		self.cancelButton = wx.Button(self, id=wx.ID_CANCEL, label=_("&Cancel"))
		self.cancelButton.Bind(wx.EVT_BUTTON, self.onCancel)
		s.Add(self.cancelButton, 0, wx.ALL | wx.ALIGN_RIGHT, 10)
		self.Bind(wx.EVT_CLOSE, self.onCancel)
		self.SetSizerAndFit(s)

	def onCancel(self, evt):
		self.cancelled = True
		self.cancelButton.Enable(False)
		self.cancelButton.SetLabel(_("Cancelling..."))

	def update(self, done, total, speed, elapsed):
		if total > 0:
			frac = min(1.0, done / total)
			self.gauge.SetValue(int(frac * 1000))
			remain = (total - done) / speed if speed > 0 else None
			txt = _(
				"{pct:.0f} percent - {done} of {total}\n"
				"Speed: {speed}/s\n"
				"Elapsed: {el}   Remaining: {rem}"
			).format(pct=frac * 100, done=fmtSize(done), total=fmtSize(total),
			         speed=fmtSize(speed), el=fmtTime(elapsed),
			         rem=fmtTime(remain))
		else:
			self.gauge.Pulse()
			txt = _("{done} downloaded\nSpeed: {speed}/s\nElapsed: {el}").format(
				done=fmtSize(done), speed=fmtSize(speed), el=fmtTime(elapsed))
		# ChangeValue keeps the caret where the user is reading.
		pos = self.status.GetInsertionPoint()
		self.status.ChangeValue(txt)
		try:
			self.status.SetInsertionPoint(min(pos, len(txt)))
		except Exception:
			pass

	def announce(self, msg):
		ui.message(msg)


def _ui(dlg, func, *args):
	"""Call a dialog method on the main thread, unless it is already gone."""
	def run():
		try:
			if dlg and not getattr(dlg, "_closed", False):
				func(*args)
		except RuntimeError:
			pass  # the window was destroyed in the meantime
	wx.CallAfter(run)


def head_size(url, timeout=15):
	"""Return the download size in bytes from a HEAD request, or None."""
	try:
		req = urllib.request.Request(url, method="HEAD",
		                             headers={"User-Agent": "offlineAI"})
		with urllib.request.urlopen(req, timeout=timeout) as resp:
			cl = resp.headers.get("Content-Length")
			return int(cl) if cl else None
	except Exception:
		return None


def download(parent, url, dest, model_name, on_done):
	"""Start a download with a progress dialog. Calls on_done(ok, err) on the
	main thread when finished. Returns the progress dialog, or None if the same
	file is being downloaded already: two downloads writing one file would mix
	their data into a corrupt model."""
	key = _key(dest)
	with _activeLock:
		running = _active.get(key)
	if running is not None:
		try:
			running.Raise()
		except RuntimeError:
			pass
		wx.CallAfter(on_done, False, _("this file is already being downloaded"))
		return None
	# The dialog belongs to NVDA's main window, not to the window it was started
	# from: closing that one used to leave the download running with no window
	# and no way to cancel it.
	import gui
	dlg = DownloadProgressDialog(gui.mainFrame, model_name)
	with _activeLock:
		_active[key] = dlg
	dlg.Show()
	threading.Thread(target=_worker, args=(url, dest, dlg, on_done),
	                 daemon=True).start()
	return dlg


class _Cancelled(Exception):
	pass


def _readMeta(tmp):
	"""What the partial file is a part of: {"url", "etag", "total"}."""
	try:
		with open(tmp + ".meta", "r", encoding="utf-8") as f:
			meta = json.load(f)
		return meta if isinstance(meta, dict) else {}
	except (OSError, ValueError):
		return {}


def _writeMeta(tmp, url, etag, total):
	try:
		with open(tmp + ".meta", "w", encoding="utf-8") as f:
			json.dump({"url": url, "etag": etag, "total": total}, f)
	except OSError as e:
		log.warning("offlineAI: cannot write download details: %s" % e)


def _removeQuietly(path):
	try:
		os.remove(path)
	except OSError:
		pass


def _open(url, have=0):
	headers = {"User-Agent": "offlineAI"}
	if have > 0:
		headers["Range"] = "bytes=%d-" % have
	return urllib.request.urlopen(
		urllib.request.Request(url, headers=headers), timeout=30)


def _rangeOf(resp):
	"""(start, total) of a 206 answer, or (None, 0)."""
	m = re.match(r"bytes (\d+)-\d+/(\d+)", resp.headers.get("Content-Range") or "")
	return (int(m.group(1)), int(m.group(2))) if m else (None, 0)


def _worker(url, dest, dlg, on_done):
	"""Download to <dest>.part and rename when complete. An interrupted
	download is resumed from where it stopped (HTTP Range) the next time, which
	matters for multi-gigabyte models on unreliable connections."""
	tmp = dest + ".part"
	start = time.time()
	lastPct = 0
	lastUi = 0.0
	done = 0
	total = 0
	try:
		d = os.path.dirname(dest)
		if d and not os.path.isdir(d):
			os.makedirs(d)
		have = os.path.getsize(tmp) if os.path.isfile(tmp) else 0
		meta = _readMeta(tmp)
		if have > 0 and meta.get("url") not in (None, url):
			# The partial file came from another address with the same file name.
			have = 0
		try:
			resp = _open(url, have)
		except urllib.error.HTTPError as e:
			if e.code == 416 and have > 0:
				# The partial file is stale or already complete: start again.
				have = 0
				resp = _open(url)
			else:
				raise
		if have > 0 and getattr(resp, "status", 200) == 206:
			start_at, whole = _rangeOf(resp)
			etag = resp.headers.get("ETag")
			if (start_at != have
					or (meta.get("total") and meta["total"] != whole)
					or (meta.get("etag") and etag and meta["etag"] != etag)):
				# The file on the server has changed: joining the two halves
				# would give a corrupt model that looks complete.
				resp.close()
				have = 0
				resp = _open(url)
		with resp:
			resumed = have > 0 and getattr(resp, "status", 200) == 206
			if not resumed:
				have = 0
			length = int(resp.headers.get("Content-Length", 0) or 0)
			total = (have + length) if length > 0 else 0
			done = have
			_writeMeta(tmp, url, resp.headers.get("ETag"), total)
			session = 0
			chunk = 1024 * 256
			with open(tmp, "ab" if resumed else "wb") as f:
				while True:
					if dlg.cancelled:
						raise _Cancelled()
					buf = resp.read(chunk)
					if not buf:
						break
					f.write(buf)
					done += len(buf)
					session += len(buf)
					now = time.time()
					if now - lastUi >= 0.5:
						lastUi = now
						elapsed = now - start
						speed = session / elapsed if elapsed > 0 else 0
						_ui(dlg, dlg.update, done, total, speed, elapsed)
					if total > 0:
						pct = int(done * 100 / total)
						if pct >= lastPct + 10:
							lastPct = pct - (pct % 10)
							if lastPct < 100:
								_ui(dlg, dlg.announce,
								    _("{p} percent").format(p=lastPct))
		if total > 0 and done < total:
			# The connection dropped. Keep the partial file for resuming.
			raise IOError(_("the connection was interrupted at {p} percent; "
			                "press Download again to resume").format(
				p=int(done * 100 / total)))
		if total > 0 and os.path.getsize(tmp) != total:
			_removeQuietly(tmp)
			raise IOError(_("the downloaded file has the wrong size; please "
			                "download it again"))
		os.replace(tmp, dest)
		_removeQuietly(tmp + ".meta")
		wx.CallAfter(_finish, dlg, on_done, True, None)
	except _Cancelled:
		# Keep the partial file: pressing Download again resumes from it
		# instead of starting a multi-GB download over (same as an
		# interrupted connection; stale partials are still handled by the
		# 416 branch above).
		if total > 0 and done < total:
			msg = _("Cancelled at {p} percent; press Download again to resume.").format(
				p=int(done * 100 / total))
		else:
			msg = _("Cancelled.")
		wx.CallAfter(_finish, dlg, on_done, False, msg)
	except Exception as e:
		log.warning("offlineAI download failed: %s" % e)
		wx.CallAfter(_finish, dlg, on_done, False, str(e))
	finally:
		with _activeLock:
			_active.pop(_key(dest), None)


def _finish(dlg, on_done, ok, err):
	try:
		dlg._closed = True
		dlg.Destroy()
	except Exception:
		pass
	try:
		on_done(ok, err)
	except RuntimeError:
		pass  # the window that started the download was closed
