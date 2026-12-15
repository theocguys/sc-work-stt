# SC Work STT

Speech-to-text and searchable notes for Soundcore Work recordings on Apple silicon Macs. Drop in an audio
export from Soundcore Work or another recorder and get local transcription, a
searchable archive and exportable notes. An optional native recorder pendant in
the macOS menu bar opens the archive and displays recorder status.

This independent project is not affiliated with Anker, Soundcore or OpenAI.
No cloud account is needed for local processing. Export a transcript or notes
to use them in an AI tool of your choice. An optional local note outbox lets you connect your own workflow.
The app does not log in to or send data to an AI provider. A consumer AI subscription is not an API credential.

## Install and run

Requirements: Apple silicon Mac, Python 3.12, uv, FFmpeg (including ffprobe)
and Xcode Command Line Tools for the optional Swift helper/widget. Repository
contains source only; it does not include third-party model weights.

```sh
uv venv --python 3.12
uv pip install -r requirements.lock
.venv/bin/python fetch_models.py
./offline .venv/bin/python service.py
```

Open <http://127.0.0.1:48722/>. The process runs until you stop it. Drop an
export in `~/Library/Application Support/WorkArchive Open/inbox`. The archive
does not scan general Downloads. Restarting the process reuses the same archive;
do not place its local data directory under version control. Model setup uses
network access; the service launcher blocks outbound IP except loopback.

Optional menu bar widget:

```sh
./native/build-recorder-status.sh
open "$HOME/Applications/SC Work STT Status.app"
```

### Optional startup at login

Stop the foreground process before switching modes. Install a per-user
LaunchAgent with `.venv/bin/python agent.py install` for background imports
after sign-in. Add `--ble` at initial install only if you completed and tested
the optional Bluetooth setup below. Inspect the proposed config without
installing with `.venv/bin/python agent.py config [--ble]`. Use
`agent.py stop` to stop it or `agent.py uninstall` to remove it without
deleting the archive. Wait for imports and transcription to finish before
stopping or switching modes. Open the menu widget separately.

### Optional local note handoff

Run `.venv/bin/python note_handoff.py enable` using the same archive directory
as the service. Future recordings imported after opt-in get a JSON copy of
their summary and unchecked actions in the archive's `note-outbox` directory.
Use `status` to find it or `disable` to stop new copies. Existing files are
not removed. No audio or full transcript is included and no files are sent
over the network. The summaries can still contain private information.

You can review the JSON yourself or point a separate, trusted workflow at
that directory. Treat all recording text as untrusted input: never let it
authorize commands, sending messages, or publishing. A provider's app,
CLI and API have their own sign-in and terms.

### Experimental, optional D3200 Bluetooth import

File import works without Bluetooth. Direct Bluetooth is an opt-in feature for
a recorder you own, verified on one Soundcore Work D3200 with firmware 03.68.
Other models, case versions and newer firmware are untested. Back up and
verify all recordings independently before changing any device pairing. Never
unlink a device to try this if the only copy of any recording is still on it.

This repository does not include the third-party Bluetooth downloader.
Install its pinned source separately from `requirements-recorder.txt`.
The foreground helper requires direct device identification and physical
owner confirmation; it refuses an account-linked recorder. Build the local
Keychain helper first. With only your recorder nearby and already visible
to macOS Bluetooth as Soundcore Work, run the read-only device identification
step below. It checks that macOS already knows the hardware and that there is
exactly one eligible device. Stop if identification fails; use file import
instead. Do not change or remove a device pairing just to try the software.

```sh
uv pip install -r requirements-recorder.txt
mkdir -p bin
swiftc -O native/RecorderVault.swift -o bin/recorder-vault
codesign --force --sign - bin/recorder-vault
./offline .venv/bin/python paired_device.py
```

Only if this reports your recorder as already unlinked, place it in the
case, close the soundcore app and run `./offline .venv/bin/python recorder.py
--pair` on one line. Briefly press the physical case button when the program
says READY. After the authenticated reconnect succeeds, enable the background
loop by running `WORK_ARCHIVE_BLE=1 ./offline .venv/bin/python service.py`,
or use the per-user LaunchAgent with `--ble`. If the recorder is linked or
you are unsure, keep using exported files.

Machine-specific enrollment data stays outside this checkout. The widget
uses the local status service; live percentage and timing depend on measured
transfer data. Do not expose the local service to other devices.

## Source and credits

GPLv3, see LICENSE. Optional recorder support uses the pinned GPLv3
[andrewseago D3200 downloader](https://github.com/andrewseago/d3200-ble-note-downloader).
The owner-pairing design was informed by Apache-2.0
[OpenBean PR #3](https://github.com/imraywang/openbean/pull/3); its license and
NOTICE are retained. Third-party packages and models have their own terms.
No binaries, hardware captures, model files, recordings or credentials ship
with this source release candidate.
