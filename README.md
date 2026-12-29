# Your Workout Companion

**A voice companion for lifting alone. It should feel like calling a friend who also remembers your sets.**

You talk; there is nothing to type. It chats, jokes and listens, notes your sets, answers "what did I lift last time?", runs the rest timer and, if you allow it, remembers things you tell it. It always says that it is an AI, and it is not a coach.

| Home | A call | Memory | Welcome |
|---|---|---|---|
| ![Home screen with the orb](docs/images/home.png) | ![Call with a saved set, a rest timer and a saved memory](docs/images/call-memory.png) | ![Memory page with two switches and a list](docs/images/memory.png) | ![Welcome screen](docs/images/preferences.png) |

*Simulator screenshots with sample data.*

## Status

**Ready to install, once that is possible (2026-12-28).** It is a personal project, not a product.

| | |
|---|---|
| Works on the PC and in the iPhone simulator | yes |
| Live tests with the real Gemini voice | passed, with made-up lines only |
| On a real iPhone | **never yet.** AltServer, the free way to install it from Windows, currently cannot sign in |
| Real conversations | **not yet.** The free voice service may use what it hears, so a private enough service has to be chosen first |

## What it does

- **Silent logging.** "Save that set" saves it. A new record saves itself. "Actually it was sixty five" corrects it. Plans, stories and other people's lifts are not counted.
- **Checked answers.** Past sets, records, rest time and memories are looked up, spoken, recognized again on the PC and compared before you hear them. If the voice says anything else, the answer is shown on screen as "Not spoken".
- **Personal memory, off until you agree.** The app keeps small facts such as "Alex is your coworker". Private things only if you clearly ask. You can see, change and delete everything.
- **Like a phone call.** Interrupt it, mute yourself, ask it to be quiet, or lose the connection and come back.

## How it works

```text
iPhone app (SwiftUI)                        Backend on the Windows PC (Python, FastAPI)
  microphone -> on-device recognition          rules and tools -> SQLite (per profile)
  text  -- WebSocket, pinned TLS, token -->    engine --> voice: mock, or Gemini Live (made-up lines only)
  plays checked sound  <----------------       held answer -> local recognizer -> fact check -> released or "Not spoken"
```

The main idea: **the voice model may talk and suggest, but the app decides.** What counts as a finished set, a record, a correction or a memory is decided by the app from the user's own words. Your voice is never stored or uploaded as sound, only the recognized text is used.

| Part | Built with |
|---|---|
| [ios/](ios/README.md) | SwiftUI, on-device speech recognition, no third-party packages |
| [backend/](backend/README.md) | Python, FastAPI, WebSockets, SQLite, faster-whisper for checking |
| Voice | Gemini Live behind a replaceable interface, plus a mock voice for tests |
| Builds | GitHub Actions with a macOS simulator, started by hand |

## Test results

| Check | Result |
|---|---|
| Backend tests, mock voice | 218 pass |
| iPhone simulator | 46 unit tests and 7 touch tests pass |
| Last live test, two calls | 30 of 30 |
| Wrong sentences read by a synthetic voice | 45 of 45 refused; 36 of 36 right ones accepted |
| Time until a checked answer is heard | 3.1 to 5.4 s in the last live test; the 2 s goal is **not** met |
| Normal chat | usually starts after 1 to 2 s |

These are small samples, measured on one PC. They say nothing about a real phone.

## Try it (Windows CMD, no account needed)

Needs Python 3.12.

```bat
cd /d "%USERPROFILE%\Projects\YourWorkoutCompanion\backend"
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt
.venv\Scripts\python -m client.demo
.venv\Scripts\python -m client.memory_demo
.venv\Scripts\python -m unittest discover -s tests -t .
```

The first demo plays one whole call, the second three calls with memory, a restart and a second person. Both use sample data and a **mock voice**: text, not speech. Nothing leaves the PC. Typing to it yourself, the live test and the home network are explained in [backend/README.md](backend/README.md).

## Where data lives

Everything is on this PC, in `backend\data\companion.db`: sets, records, preferences and, only with consent, memories. No audio and no transcript is stored. The phone keeps its access token in the Keychain. A live voice service gets the text of the current call and only the facts an answer needs; in this version those are always made-up lines. To back up, stop the server and copy the `data` folder; a copy also contains memories you delete later.

## If something does not work

| You see | Do |
|---|---|
| `BLOCKED: all 4 live connections...` | The app's own daily limit. Wait for the time it names |
| `the live connection did not open: ...` | The reason follows, for example a wrong key or no network. Do not repeat it more than once |
| "This phone is not enrolled" | Make a new code: `.venv\Scripts\python -m ywc pair` |
| "Server certificate does not match" | Compare the fingerprint with the one `ywc certs` printed. Never accept another one |
| A page or call does not load on the home network | Is `ywc serve` running, on the same network, and allowed in Windows Firewall for private networks? |

## Known limits

- English only. The rules that read sets and memories were tested on made-up sentences and will miss some real ones.
- Normal chat is played while it arrives, so a wrong claim there can only be cut off after it starts.
- With Gemini, chat gets slower after a memory was spoken, and deleting that memory needs a new call.
- Bluetooth, the locked screen, the real microphone and VoiceOver have not been tried on a phone.

**Next:** an official AltServer fix, then the [device checklist](docs/device-checklist.md). Unofficial installers are ruled out. Real conversations need an approved voice service, whatever happens with the installation.

## Read more

| | |
|---|---|
| [docs/data-rules.md](docs/data-rules.md) | What counts as a set, a record or a correction, and what is saved when |
| [docs/memory.md](docs/memory.md) | What the companion may remember, and how it is checked |
| [docs/protocol.md](docs/protocol.md) | Messages between phone and backend |
| [docs/device-checklist.md](docs/device-checklist.md) | What still has to be tried on a phone |

Designed, directed and tested by one person, with AI tools used for planning and for writing the code.
