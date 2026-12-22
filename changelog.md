# Offline AI 1.0.3

This release fixes problems found in a complete review of the add-on.

**Your data**

- Settings and chat history are no longer wiped when their file is damaged or briefly locked by another program. A damaged file is kept beside the new one.
- Importing a damaged backup no longer destroys the current settings, chats or voices, and a failed export no longer destroys an earlier backup.
- Opening another chat or starting a new one while an answer was being written mixed the two and saved the result. This is now refused until the answer is finished.
- Deleting the chat that is open really deletes it. It used to come back with the next answer.
- Batch transcription never overwrites existing files, such as your own notes next to a recording.
- Trying the presets no longer loses a system prompt you wrote yourself: "Custom..." brings it back.

**Downloads and models**

- The same file cannot be downloaded twice at once, and a partial download is only continued if it belongs to the same file. Both could produce a corrupt model that looked complete.
- Downloads go on, with their progress window, when you close the window they were started from.
- DeepSeek-R1, ALLaM and AceGPT models now use their correct prompt format. DeepSeek-R1 showed parts of its reasoning in the answer.
- When a model spends its whole answer limit on reasoning, you are told so instead of getting an empty answer.
- The random seed is really random. The first answer after loading a model was always drawn the same way.
- HuggingFace search lists the files of the first result, never shows the files of another repository, hides split models that cannot be loaded, and says when there is no connection.
- The catalog address can be corrected, failed refreshes are reported, and models from a remote catalog stay in the list.
- A model file on your own disk can be used even if the built-in list has one with the same name.

**Commands and windows**

- The "OCR an image file" and "describe an image file" commands no longer silence NVDA while the file dialog is open.
- Stop now stops a whole PDF page range, a quick action that has not started answering yet, and speech between two sentences. A stopped action no longer opens a window or replaces the clipboard with half a result.
- Closing the OCR window also ends the PDF pages being read, and closing one window no longer disturbs speech or OCR started elsewhere.
- In the Quick Launcher, Escape closes it and Enter works in the list.
- NVDA no longer waits for a transcription or a loading model when it exits.

**Speech and transcription**

- Audio files whose names contain Arabic or other non-Latin letters are opened directly, without FFmpeg. Speech and OCR use the short form of such paths where Windows provides one.
- Failed speech is reported. It was silent, or announced as finished or saved.
- Long texts can be spoken and saved as WAV; they are generated in pieces and joined.
- Numbers and names such as 3.14 and example.com are no longer split when reading aloud.
- FFmpeg runs without a console window, and Stop works while it is decoding.
- After Stop, a transcript is announced as partial instead of complete.

GPU acceleration (#8) is not part of this release: the bundled engines run on the CPU.

Validation: 37 automated regression tests; the add-on's windows were run in a simulated NVDA environment on Linux; the chat and speech recognition code was run with real models. This release has not been tested with NVDA on Windows.

## 1.0.2

- Added a complete Arabic interface, installation description, user guide and changelog, with right-to-left HTML help.
- Fixed lost leading punctuation and punctuation-only text when splitting long selections for translation or proofreading. Token truncation now respects the budget even for a single multi-token character.
- Prevented idle cleanup, shutdown and model deletion from closing a native model while a request is using it. Shutdown cleanup is deferred until the active request releases the engine.
- Validated backup manifests before import and allowed restoration into a new configuration directory. Backup content labels and quick-action reasoning cues are now translatable.
- Regenerated the translation template, including the previously missing cancelled-download message.
- Merged Dependabot updates for actions/download-artifact v8 (#4) and softprops/action-gh-release v3 (#3).

GPU/NPU acceleration remains unsupported by the bundled CPU engines; enhancement request #8 remains open. Arabic speech recognition and language-model tasks are available, but the bundled speech-synthesis model does not support Arabic speech output.

Validation: 11 platform-independent regression tests passed. Arabic translation placeholders, catalog completeness, compiled translations and packaged documentation were checked. The add-on was built with SCons. Interactive Windows/NVDA and native engine execution were not tested in this Linux environment.

Thanks to @animeshahilya for the earlier download and hardware-documentation contributions, and Dependabot for the build updates.

## 1.0.1

- Cancelled model downloads retain partial files and can resume when the server supports range requests (#7).
- Clarified CPU, GPU and NPU hardware support (#6).
- Updated build automation dependencies (#2, #5).
