"""Regression tests for downloads, saved data, text handling and the model
catalog. NVDA, wx and the native engines are stubbed, so they run anywhere."""
import hashlib
import http.server
import importlib
import json
import logging
import os
from pathlib import Path
import sys
import tempfile
import threading
import types
import unittest
from unittest.mock import patch
import zipfile

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / 'addon/globalPlugins/offlineAI'


class ModuleTest(unittest.TestCase):
    """Loads the add-on's modules as a package, without its wx entry point."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.dir = Path(temp.name)
        package = types.ModuleType('oai_under_test')
        package.__path__ = [str(SOURCE)]

        class Dialog:
            pass
        stubs = {
            'oai_under_test': package,
            'addonHandler': types.SimpleNamespace(initTranslation=lambda: None),
            'logHandler': types.SimpleNamespace(log=logging.getLogger('test')),
            'globalVars': types.SimpleNamespace(
                appArgs=types.SimpleNamespace(configPath=str(self.dir))),
            'ui': types.SimpleNamespace(message=lambda *a: None),
            'gui': types.SimpleNamespace(mainFrame=None),
            'wx': types.SimpleNamespace(
                Dialog=Dialog, CallAfter=lambda f, *a: f(*a)),
        }
        for patcher in (patch.dict(sys.modules, stubs),
                        patch('builtins._', lambda text: text, create=True)):
            patcher.start()
            self.addCleanup(patcher.stop)
        logging.disable(logging.CRITICAL)
        self.addCleanup(logging.disable, logging.NOTSET)

    def load(self, name):
        return importlib.import_module('oai_under_test.' + name)


class SavedDataTests(ModuleTest):
    def test_damaged_config_is_kept_aside(self):
        store = self.load('store')
        path = Path(store.configPath())
        path.write_text('{"custom_models": [1, 2', encoding='utf-8')
        store.updateSettings(top_k=7)
        self.assertEqual(store.loadSettings()['top_k'], 7)
        kept = list(path.parent.glob('config.json.corrupt-*'))
        self.assertEqual([p.read_text() for p in kept], ['{"custom_models": [1, 2'])

    def test_locked_config_is_never_overwritten(self):
        store = self.load('store')
        store.setValue('user_presets', [{'name': 'mine'}])
        before = Path(store.configPath()).read_text()
        with patch.object(store, 'open', side_effect=PermissionError('locked'), create=True), \
                patch.object(store.time, 'sleep'):
            store.setValue('x', 1)
            store.updateSettings(top_k=1)
            store.saveSettings({'top_k': 1})
        self.assertEqual(Path(store.configPath()).read_text(), before)

    def test_history_survives_damage_and_locks(self):
        store, history = self.load('store'), self.load('history')
        history.save_session('a', [{'role': 'user', 'text': 'q'}])
        path = Path(history._historyPath())
        before = path.read_text()
        with patch.object(store, 'open', side_effect=PermissionError('locked'), create=True), \
                patch.object(store.time, 'sleep'):
            with self.assertRaises(OSError):
                history.save_session('b', [])
            self.assertFalse(history.delete_session('a'))
        self.assertEqual(path.read_text(), before)
        path.write_text('{broken')
        history.save_session('b', [])
        self.assertEqual(len(list(path.parent.glob('*.corrupt-*'))), 1)
        self.assertTrue(history.delete_session('b'))
        self.assertEqual(history.list_sessions(), [])

    def _backup(self, **members):
        path = self.dir / 'backup.zip'
        with zipfile.ZipFile(path, 'w') as z:
            z.writestr('offlineAI_backup.json', json.dumps(
                {'version': 1, 'contents': list(members)}))
            for name, data in members.items():
                z.writestr({'config': 'config/offlineAI_config.json',
                            'history': 'history/chat_history.json'}.get(name, name), data)
        return path

    def test_damaged_backup_changes_nothing(self):
        backup = self.load('backup')
        config, hist = self.dir / 'c.json', self.dir / 'h.json'
        for members in ({'config': '{}', 'history': 'junk'},
                        {'config': 'junk', 'history': '{"sessions": []}'},
                        {'config': '{}', 'history': '[]'}):
            config.write_text('"config"')
            hist.write_text('"history"')
            done, err = backup.restore_backup(
                self._backup(**members), str(config), str(hist), None)
            self.assertIsNone(done)
            self.assertTrue(err)
            self.assertEqual((config.read_text(), hist.read_text()),
                             ('"config"', '"history"'))

    def test_voice_names_cannot_leave_the_folder(self):
        backup = self.load('backup')
        voices = self.dir / 'voices'
        done, err = backup.restore_backup(self._backup(**{
            'voice_profiles/D:evil.wav': 'x', 'voice_profiles/../up.wav': 'x',
            'voice_profiles/ok.wav': 'x'}), str(self.dir / 'c'), None, str(voices))
        self.assertIsNone(err)
        self.assertEqual(os.listdir(voices), ['ok.wav'])

    def test_failed_backup_keeps_the_old_one(self):
        backup = self.load('backup')
        target, config = self.dir / 'b.zip', self.dir / 'c.json'
        target.write_text('old good backup')
        config.write_text('{}')
        with patch.object(backup.zipfile.ZipFile, 'write', side_effect=OSError('full')):
            self.assertFalse(backup.create_backup(str(target), str(config), None, None)[0])
        self.assertEqual(target.read_text(), 'old good backup')
        self.assertFalse(os.path.exists(str(target) + '.tmp'))


class Server(http.server.BaseHTTPRequestHandler):
    files = {}
    requests = []

    def do_GET(self):
        data = self.files[self.path]
        tag = '"%s"' % hashlib.md5(data).hexdigest()
        start = 0
        rng = self.headers.get('Range')
        self.requests.append(rng)
        if rng:
            start = int(rng[6:-1])
            if start >= len(data):
                self.send_error(416)
                return
            self.send_response(206)
            self.send_header('Content-Range', 'bytes %d-%d/%d' % (
                start, len(data) - 1, len(data)))
        else:
            self.send_response(200)
        self.send_header('ETag', tag)
        self.send_header('Content-Length', str(len(data) - start))
        self.end_headers()
        self.wfile.write(data[start:])

    def log_message(self, *args):
        pass


class DownloadTests(ModuleTest):
    def setUp(self):
        super().setUp()
        self.dl = self.load('downloader')
        self.a, self.b = os.urandom(700000), os.urandom(700000)
        Server.files = {'/a': self.a, '/b': self.b}
        Server.requests = []
        server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Server)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.base = 'http://127.0.0.1:%d' % server.server_port
        self.dest = self.dir / 'models' / 'model.gguf'
        self.part = Path(str(self.dest) + '.part')
        self.result = []

    def run_worker(self, url):
        dlg = types.SimpleNamespace(cancelled=False, update=lambda *a: None,
                                    announce=lambda *a: None, Destroy=lambda: None)
        with patch.dict(os.environ, {'no_proxy': '*'}):
            self.dl._worker(self.base + url, str(self.dest), dlg,
                            lambda ok, err: self.result.append((ok, err)))
        return self.result[-1]

    def leave_partial(self, data, size, url, **meta):
        self.dest.parent.mkdir(exist_ok=True)
        self.part.write_bytes(data[:size])
        if url:
            self.dl._writeMeta(str(self.part), self.base + url,
                               meta.get('etag'), meta.get('total', len(data)))

    def test_plain_download(self):
        self.assertEqual(self.run_worker('/a'), (True, None))
        self.assertEqual(self.dest.read_bytes(), self.a)
        self.assertEqual(os.listdir(self.dest.parent), ['model.gguf'])

    def test_resume(self):
        for url in ('/a', None):    # None: partial file left by an older version
            self.leave_partial(self.a, 300000, url)
            self.assertEqual(self.run_worker('/a'), (True, None))
            self.assertEqual(Server.requests, ['bytes=300000-'])
            self.assertEqual(self.dest.read_bytes(), self.a)
            Server.requests.clear()
            self.dest.unlink()

    def test_other_address_starts_again(self):
        self.leave_partial(self.a, 300000, '/a')
        self.assertEqual(self.run_worker('/b'), (True, None))
        self.assertEqual(self.dest.read_bytes(), self.b)

    def test_changed_file_starts_again(self):
        self.leave_partial(self.b, 300000, '/a', etag='"old"')
        self.assertEqual(self.run_worker('/a'), (True, None))
        self.assertEqual(self.dest.read_bytes(), self.a)

    def test_oversized_partial_starts_again(self):
        self.leave_partial(self.b * 2, 900000, None)
        self.assertEqual(self.run_worker('/a'), (True, None))
        self.assertEqual(self.dest.read_bytes(), self.a)

    def test_same_file_is_not_downloaded_twice(self):
        raised = []
        self.dl._active[self.dl._key(str(self.dest))] = types.SimpleNamespace(
            Raise=lambda: raised.append(1))
        self.assertIsNone(self.dl.download(
            None, self.base + '/a', str(self.dest), 'x',
            lambda ok, err: self.result.append((ok, err))))
        self.assertFalse(self.result[0][0])
        self.assertEqual((raised, Server.requests), ([1], []))


class TextTests(ModuleTest):
    def test_numbers_and_names_stay_whole(self):
        split = self.load('tts').split_sentences
        text = 'Pi is 3.14 and version 2.5.1 at example.com costs 1,000.50.'
        self.assertEqual(split(text), [text])
        self.assertEqual(split('كيف الحال؟ بخير.', max_chars=12), ['كيف الحال؟', 'بخير.'])
        self.assertEqual(split('你好。再见！', max_chars=4), ['你好。', '再见！'])
        self.assertEqual(split('one\n\ntwo', max_chars=4), ['one', 'two'])
        self.assertTrue(all(len(c) <= 50 for c in split('word ' * 500, max_chars=50)))

    def test_tables(self):
        fmt = self.load('tables').format_tables
        code = '```\n| a | b |\n|---|---|\n| 1 | 2 |\n```'
        self.assertEqual(fmt(code), code)
        self.assertIn('3', fmt('| a | b |\n|---|---|\n| 1 | 2 | 3 |'))

    def test_extra_languages_have_names(self):
        langs = self.load('langs')
        self.assertIn('Kyrgyz', langs.translationInstruction('ky'))
        self.assertIn('Kurdish', langs.translationInstruction('ckb'))


class SpeechTests(ModuleTest):
    def test_failure_never_touches_the_target(self):
        tts = self.load('tts')
        target = self.dir / 'speech.wav'
        target.write_bytes(b'old')
        with patch.object(tts, '_synthesize_one', return_value=(None, 'engine failed')):
            self.assertEqual(tts.synthesize('hi', '', out_path=str(target)),
                             (None, 'engine failed'))
        self.assertEqual(target.read_bytes(), b'old')

    def test_long_text_is_joined(self):
        import wave
        tts = self.load('tts')
        tts.set_temp_dir(str(self.dir))
        texts = []

        def one(text, *args, **kwargs):
            texts.append(text)
            fd, path = tts._mktemp('.wav', 'offlineAI_tts_')
            os.close(fd)
            with wave.open(path, 'wb') as w:
                w.setparams((1, 2, 24000, 0, 'NONE', ''))
                w.writeframes(b'\0\0' * 100)
            return path, None
        target = self.dir / 'out.wav'
        with patch.object(tts, '_synthesize_one', side_effect=one):
            self.assertIsNone(tts.synthesize('A sentence. ' * 400, '', out_path=str(target))[1])
        with wave.open(str(target)) as w:
            self.assertEqual(w.getnframes(), 100 * len(texts))
        self.assertGreater(len(texts), 1)
        self.assertEqual(os.listdir(self.dir), ['out.wav'])

    def test_stop_between_pieces(self):
        tts, store = self.load('tts'), self.load('store')

        def one(*args, **kwargs):
            tts.cancel_all()
            return str(self.dir / 'none.wav'), None
        with patch.object(tts, '_synthesize_one', side_effect=one) as run:
            err = tts.synthesize('A sentence. ' * 400, '')[1]
        self.assertIsInstance(err, store.Cancelled)
        self.assertEqual(run.call_count, 1)

    def test_reader_reports_total_failure(self):
        tts = self.load('tts')
        said, errors = [], []
        reader = tts.DocumentReader('', on_status=said.append, on_error=errors.append)
        with patch.object(tts, 'synthesize', return_value=(None, 'no engine')):
            reader.start('hello')
            reader._playThread.join(5)
        self.assertEqual(len(errors), 1)
        self.assertNotIn('Finished reading.', said)

    def test_transcripts_never_overwrite(self):
        src = (SOURCE / 'whisper_ui.py').read_text(encoding='utf-8')
        body = src[src.index('def _freeName'):src.index('def _batchWorker')]
        scope = {'os': os}
        exec(body.replace('\n\t', '\n'), scope)
        base = str(self.dir / 'talk')
        self.assertEqual(scope['_freeName'](base, 'txt'), base + '.txt')
        Path(base + '.txt').write_text('notes')
        self.assertEqual(scope['_freeName'](base, 'txt'), base + ' (2).txt')


class DictationTests(ModuleTest):
    def test_queue_and_shutdown(self):
        ctrl = self.load('dictation').DictationController()
        done = []
        with patch.object(ctrl, '_transcribe', side_effect=lambda a, m, o: done.append(a)):
            for i in range(200):
                with ctrl._workerLock:
                    ctrl._pending += 1
                    ctrl._jobs.put((i, '', {}))
                    if ctrl._worker is None:
                        ctrl._worker = threading.Thread(target=ctrl._drain)
                        ctrl._worker.start()
            worker = ctrl._worker
            if worker:
                worker.join(5)
        self.assertEqual(done, list(range(200)))
        self.assertEqual(ctrl._pending, 0)
        ctrl._modelLock.acquire()   # a transcription that does not end
        with patch.object(ctrl, '_modelLock', types.SimpleNamespace(
                acquire=lambda timeout: False)):
            ctrl.shutdown()
        self.assertTrue(ctrl._abort.is_set())


class ModelTests(ModuleTest):
    def test_catalog_formats(self):
        catalog = self.load('catalog')
        models = catalog.load_local_models()
        raw = json.loads((SOURCE / 'models.json').read_text(encoding='utf-8'))['models']
        self.assertEqual(len(models), len(raw))
        for m in models:
            if 'DeepSeek' in m['filename']:
                self.assertEqual(m['prompt_format'], 'auto')
        self.assertEqual(catalog.guess_prompt_format(
            'bartowski/DeepSeek-R1-Distill-Qwen-7B-GGUF'), 'auto')

    def test_local_file_and_name_collisions(self):
        catalog = self.load('catalog')
        builtin = catalog.load_local_models()[0]
        local = self.dir / builtin['filename']
        local.write_bytes(b'GGUF')
        merged = catalog.build_catalog([{
            'name': 'mine', 'filename': local.name, 'url': 'x', 'local_path': str(local)}])
        self.assertEqual([m['name'] for m in merged if m['filename'] == local.name], ['mine'])
        other = dict(builtin, url='https://example.com/' + builtin['filename'])
        renamed = catalog.resolve_collision(other, [builtin])
        self.assertNotEqual(renamed['filename'], builtin['filename'])
        self.assertIsNotNone(catalog.validate_model(renamed))
        self.assertEqual(catalog.resolve_collision(builtin, [builtin]), builtin)

    def test_remote_catalog_is_remembered(self):
        catalog = self.load('catalog')
        entry = catalog.validate_model({
            'name': 'r', 'filename': 'r.gguf', 'url': 'https://example.com/r.gguf'})
        catalog.save_cached_remote([entry])
        self.assertIn('r.gguf', [m['filename'] for m in catalog.build_catalog()])
        self.assertTrue(catalog.fetch_remote_models('nonsense')[1])

    def test_llama2_prompt(self):
        build = self.load('inference').buildPrompt
        self.assertEqual(build('llama2', 'q2', 's', [('q1', 'a1')]),
                         '[INST] <<SYS>>\ns\n<</SYS>>\n\nq1 [/INST] a1 </s><s>[INST] q2 [/INST]')

    def test_reasoning_without_opening_tag_is_hidden(self):
        engine = self.load('inference')

        class Llm:
            metadata = {'tokenizer.chat_template':
                        "{% if add_generation_prompt %}{{'<|A|><think>\\n'}}{% endif %}"}

            def n_ctx(self):
                return 2048

            def tokenize(self, data, **kwargs):
                return list(data)

            def create_chat_completion(self, messages, **kwargs):
                if messages[0]['role'] == 'system':
                    raise ValueError('System role not supported')
                self.seen = messages
                return iter([{'choices': [{'delta': {'content': t}}]} for t in self.out])
        engine._llm = llm = Llm()
        self.addCleanup(setattr, engine, '_llm', None)
        llm.out = ['secret</th', 'ink>Answer']
        self.assertEqual(engine.generate('auto', 'q', 'sys', {}), ('Answer', None))
        self.assertEqual(llm.seen, [{'role': 'user', 'content': 'sys\n\nq'}])
        llm.out = ['endless reasoning']
        text, err = engine.generate('auto', 'q', 'sys', {})
        self.assertIsNone(text)
        self.assertIn('reasoning', err)


if __name__ == '__main__':
    unittest.main()
