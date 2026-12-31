# Your Workout Companion

**A voice companion for lifting alone. It should feel like calling a friend who also remembers your sets.**

Solo workouts are lonely, and typing sets into an app between lifts is a nuisance. Here you call and talk. The companion chats, jokes and listens, notes your sets, answers "what did I lift last time?", runs the rest timer and, if you allow it, remembers things you tell it. It says that it is an AI, and it is not a coach.

| Home | A call | Memory | Welcome |
|---|---|---|---|
| ![Home screen with the orb](docs/images/home.png) | ![Call with a saved set, a rest timer and a saved memory](docs/images/call-memory.png) | ![Memory page with two switches and a list](docs/images/memory.png) | ![Welcome screen](docs/images/preferences.png) |

*iPhone simulator, sample data, an earlier build (2026-12-28). Not photos of a phone.*

## Status (2026-12-31)

A personal project and a working prototype, not a product.

| | |
|---|---|
| On an iPhone | Installed without a Mac or a paid developer account. Pairing, calls, saving and correcting sets, naming a new exercise, history after a restart, mute and a short Wi-Fi loss work, with made-up sets and a **silent test voice** |
| With the real AI voice | Only from the PC, with made-up lines spoken by nobody. The last run passed 30 of 30 checks |
| Real conversations | **Not yet.** The free voice service may use what it hears, so it never gets real speech. A suitable service costs money, and this project has no budget |

## How it works

```mermaid
flowchart LR
  subgraph phone[iPhone app, SwiftUI]
    mic[Microphone] --> rec[Speech recognition on the phone]
    play[Speaker, saved cards, history]
  end
  subgraph pc[Own server, Python and FastAPI]
    rules[Rules: finished set? correction? record?] --> db[(SQLite, per person)]
    rules --> engine[Call engine]
    engine --> check[Local recognizer and fact check]
  end
  voice[Voice model behind one interface:<br/>silent test voice, or Gemini Live with made-up lines]
  rec -- "text, pinned TLS, token" --> rules
  engine <-- "text out, sound and suggestions in" --> voice
  check -- "checked sound, or shown as Not spoken" --> play
```

The main idea: **the voice model may talk and suggest, but the app decides.**

- **Suggestions are not trusted.** The model can propose "log this set". The server looks again at the user's own words: numbers must have been said, and plans, stories, questions and other people's lifts are not sets.
- **Answers are checked before they are heard.** Facts come from the database. The spoken answer is held back, recognized again on the PC and compared. If a number is wrong, it is shown on the screen as "Not spoken" instead.
- **Every set is stored once.** Repeated messages and lost connections change nothing. Corrections change the same row, and records are worked out again from the data.
- **It asks instead of guessing.** "Did you mean 8 reps?", "Per hand or total?", "New exercise, good mornings?" Nothing is used without a clear answer.

## Privacy

- Speech is recognized on the phone. No sound is stored or sent, only the recognized text goes to your own server. Without on-device recognition the app does not listen.
- The phone accepts only the one certificate it was paired with. Its access token is in the Keychain, and everything belongs to one profile.
- Personal memory is off until the user agrees. Every memory can be seen, changed and deleted.
- A data folder for real workouts starts only without any AI service, memory or shown words, and blocks outgoing connections of the server program.
- Limits: the database is not encrypted by the app, the block covers this program and not the whole PC, and the phone's network traffic has not been measured.

## Test results

| Check | Result |
|---|---|
| Server tests, silent test voice | 319 pass. With only the packages below, 5 of them are skipped, because they need the optional package for Gemini |
| Whole calls played from start to end | 20 of 20, 19 of 19, 23 of 23 and 30 of 30 checks (the last on five different dates) |
| Wrong sentences read by a synthetic voice | 50 of 50 refused; 38 of 38 right ones accepted |
| App on the simulator | build 8: 46 unit and 7 touch tests pass. Build 9: 53 of 55 unit tests, one failed (fixed since, not built again), one skipped, touch tests not run |
| Last run with the real AI voice | 30 of 30; checked answers after 3.1 to 5.4 s. The goal of 2 s is **not** met |
| On the phone, scripted calls with made-up sets | Newest: all 3 sets right, two of them in newly named exercises, and nothing stored twice. In an earlier one, 4 of 4 sets were right, but 11 of 27 lines were recognized with a wrong word and some had to be repeated |

Small samples from one person, one PC and one phone.

## Try it (Windows, no account, no phone)

Needs Python 3.12. From the project folder:

```bat
cd backend
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt
.venv\Scripts\python -m client.demo
.venv\Scripts\python -m client.memory_demo
.venv\Scripts\python -m unittest discover -s tests -t .
```

The first demo plays one whole call, the second three calls with memory, a restart and a second person. Both use sample data and the silent test voice, and nothing leaves the PC. The tests take about four minutes. Typing to it yourself, the live test and the home network are explained in [backend/README.md](backend/README.md), the app in [ios/README.md](ios/README.md).

## Known limits

- English only. Sentences are understood with word rules that were tested on made-up lines and will miss some real ones.
- Gym words are the weak spot of recognition on the phone. A trained word list for it is in build 9; how much it helps is not measured yet.
- Not tried on a phone yet: sound, Bluetooth, the locked screen, interruptions and VoiceOver.
- Normal chat plays while it arrives, so a wrong claim there can only be cut off after it starts.
- A free installation stops after 7 days unless it is refreshed; refreshing is not proven here.

## Read more

| | |
|---|---|
| [docs/data-rules.md](docs/data-rules.md) | What counts as a set, a record or a correction, and what is saved when |
| [docs/memory.md](docs/memory.md) | What the companion may remember, and how it is checked |
| [docs/protocol.md](docs/protocol.md) | Messages between phone and server |

Designed, directed and tested by one person, with AI tools used for planning and for writing the code.
