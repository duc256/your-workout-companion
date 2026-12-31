# Backend and desktop client

The server the iPhone app will use, plus a development client that speaks the same API. No microphone anywhere in this code. Mock voice by default: it is not speech and nothing goes to Google.

## Setup (Windows CMD)

```bat
cd /d "%USERPROFILE%\Projects\YourWorkoutCompanion\backend"
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt
```

## Demo and tests

```bat
.venv\Scripts\python -m client.demo
.venv\Scripts\python -m unittest discover -s tests -t .
.venv\Scripts\python -m client.speech_check
```

The demo starts a server on a temporary database, runs a whole call, restarts the server and checks the history (20 checks). `speech_check` speaks right and wrong answers with a Windows voice and shows which ones the checker lets through; it needs the live extras below and stays on this PC.

## Personal memory

```bat
.venv\Scripts\python -m client.memory_demo
.venv\Scripts\python -m client.memory_check
```

The live version (two connections, fictional lines, rehearse first):

```bat
.venv\Scripts\python -m client.memory_demo --rehearse
.venv\Scripts\python -m client.memory_demo --live --confirm-free-tier
```

Two calls, one connection each, with a server restart in between, so the key is asked for twice. It saves the replies to `data\live-demo\final-live.wav`. It stops by itself on anything saved or kept wrongly, sound after a silent save, a lost connection, a quota warning, or two withheld replies in a row; then the second call does not start.

`client.memory_demo` plays three fictional calls with a restart and a second person (23 checks, mock voice). `client.memory_check` lets a Windows voice say right and wrong memory sentences and shows what the checker lets through; it needs the live extras below and stays on this PC. What memory does: `docs/memory.md`.

## Run and type to it

Window 1:

```bat
.venv\Scripts\python -m ywc init
.venv\Scripts\python -m ywc serve
```

Window 2:

```bat
.venv\Scripts\python -m ywc pair --fixture
.venv\Scripts\python -m client.desktop --code PASTE_THE_CODE
```

The mock voice understands sets, corrections and questions about workouts by word rules; anything else gets "I hear you." `devices` and `revoke` manage enrolled clients. Settings: copy `config.example.json` to `config.json`; `session_grace_minutes` is how long a lost call can be resumed.

## Home network (needs a certificate)

The server refuses any non-loopback address without TLS.

```bat
.venv\Scripts\python -m ywc certs --host 192.168.1.20
.venv\Scripts\python -m ywc serve --host 192.168.1.20 --tls-cert data\tls\server.crt --tls-key data\tls\server.key
.venv\Scripts\python -m client.desktop --url https://192.168.1.20:8765 --cacert data\tls\server.crt --code PASTE_THE_CODE
```

Use this PC's own address. Windows Firewall may ask to allow it; allow private networks only. An iPhone trusted this certificate on 2026-12-31; that a changed one is refused is tested on the simulator only.

## Optional live run (Gemini Live Free, fictional lines only)

Needs a Free-tier AI Studio project with no billing. Check today's use on the AI Studio limits page first. Uses 1 live connection; this backend allows 4 a day. The key is asked for at a hidden prompt.

```bat
.venv\Scripts\pip install -r requirements-live.txt
.venv\Scripts\python -m client.demo --rehearse
.venv\Scripts\python -m client.demo --live --confirm-free-tier
```

`--rehearse` is the same scenario with the mock voice. The live run stops by itself after wrong rows, sound on a silent save, a failed reply, a lost connection (it opens only one), two withheld answers in a row, or a quota warning. It saves the replies to `data\live-demo\live.wav` and the details to `live-report.json`.
