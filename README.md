# Your Workout Companion

**A voice companion for lifting alone. It should feel like calling a friend who also remembers your sets.**

Solo workouts are lonely, and typing sets into an app between lifts is a nuisance. Here you call and talk. The companion chats, jokes and listens, notes your sets, answers "what did I lift last time?", runs the rest timer and, if you allow it, remembers things you tell it. It says that it is an AI, and it is not a coach.

| Home | A call | Memory | Welcome |
|---|---|---|---|
| ![Home screen with the orb](docs/images/home.png) | ![Call with a saved set, a rest timer and a saved memory](docs/images/call-memory.png) | ![Memory page with two switches and a list](docs/images/memory.png) | ![Welcome screen](docs/images/preferences.png) |

*iPhone simulator, sample data, build 10 (2026-12-31). Not photos of a phone.*

## Status (2026-12-31)

A built and installed native iPhone prototype, frozen at build 10. Not a production release, and not in the App Store. **It has not been used in a real workout;** that test was put off, not passed.

| | |
|---|---|
| On an iPhone | Installed without a Mac or a paid developer account. Pairing, calls, saving and correcting sets, naming a new exercise, history after a restart, mute and a short Wi-Fi loss work, with made-up sets and a silent test voice. Sound, interruptions, Bluetooth and the locked screen work with a **recorded test voice** (see the results below) |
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
  check -- "workout answers: checked, or shown as Not spoken" --> play
  engine -- "ordinary chat: plays while it arrives" --> play
```

The main idea: **the voice model may talk and suggest, but the app decides.**

- **Suggestions are not trusted.** The model can propose "log this set". The server looks again at the user's own words: numbers must have been said, and plans, stories, questions and other people's lifts are not sets.
- **Answers about workouts are checked before they are heard.** This covers past sets, records, rest time and memories: the facts come from the database, the spoken answer is held back, recognized again on the PC and compared. If a number is wrong, it is shown on the screen as "Not spoken" instead. Ordinary chat is **not** checked first. It plays while it arrives, and a claim about workouts in it can only be cut off.
- **Repeats do not store a set twice.** Writes are idempotent: each belongs to the ID of one spoken line, and the same ID again only returns the stored result. This was verified in tests with repeated messages, lost connections and reconnects, and once on the phone by switching Wi-Fi off. Corrections change the same row, and records are worked out again from the data.
- **It asks instead of guessing.** "Did you mean 8 reps?", "Per hand or total?", "New exercise, good mornings?" Nothing is used without a clear answer.

## Privacy

- The original sound from the microphone is neither stored nor sent. Speech is recognized on the phone, and only the recognized text goes to your own server. Without on-device recognition the app does not listen.
- The phone accepts only the one certificate it was paired with. Its access token is in the Keychain, and everything belongs to one profile.
- Personal memory is off until the user agrees. Every memory can be seen, changed and deleted.
- A data folder for real workouts starts only without any AI service, memory or shown words, and blocks outgoing connections of the server program.
- Limits: the database is not encrypted by the app, the block covers this program and not the whole PC, and the phone's network traffic has not been measured.

## Test results

| Check | Result |
|---|---|
| Server tests, silent test voice | 319 pass here. In a fresh copy with only the packages below: 314 pass, 5 are skipped, because they need the optional package for Gemini |
| Whole calls played from start to end | 20 of 20, 19 of 19, 23 of 23 and 30 of 30 checks (the last on five different dates) |
| Wrong sentences read by a synthetic voice | 50 of 50 refused; 38 of 38 right ones accepted |
| App on the simulator | build 10: 54 of 55 unit tests pass, one is skipped (the simulator cannot build the gym word list, the phone can); 8 of 8 touch tests pass |
| Last run with the real AI voice | 30 of 30; checked answers after 3.1 to 5.4 s. The goal of 2 s is **not** met |
| On the phone, sound and calls (build 9) | 14 of 14 steps pass: speaker, interrupting, echo, short echoes, mute, quiet, Bluetooth and switching it, locked screen with talk and rest timer, Siri or alarm in between, Wi-Fi loss, timer after a restart, ending the call |
| On the phone, safety and access (build 9) | 3 of 3 pass: a wrong certificate is refused, missing speech permission is handled, VoiceOver with largest text and Reduce Motion |
| On the phone, repeated with build 10 | A set said with a pause arrives in one piece; correcting a weight, history after a restart, sound with interrupting, and the locked screen pass |
| On the phone, scripted calls with made-up sets | In one call 4 of 4 sets were right, but 11 of 27 lines were recognized with a wrong word and some had to be repeated. In a later one all 3 sets were right. With build 9, 9 reps were once stored as 49, probably because "for 9" was heard as "49"; the same kind of line was right once with build 10 |

The phone results are what the owner saw and confirmed on one iPhone on 2026-12-31. They are not automated tests, and the voice was an offline recording made on the PC, not a live AI conversation. All samples are small: one person, one PC, one phone.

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
- Gym words are the weak spot of recognition on the phone. A word list trained on the phone is active; how much it helps was not measured. A misheard number can be stored, because the first set of an exercise saves itself as a record. Saying "Actually it was 9 reps" corrects it.
- Not tried on a phone: a live AI voice, a real workout, long calls, and the noise of a gym.
- Sets with a time or a distance cannot be stored, and a set of an earlier call cannot be corrected by voice.
- An answer given while the companion is still speaking can be taken for an echo and must be repeated.
- Normal chat plays while it arrives, so a wrong claim there can only be cut off after it starts.
- A free installation stops after 7 days unless it is refreshed. AltStore lists the app, so it can be refreshed there; that this works week after week is not shown. A new installation may need a new pairing; the sets stay on the PC.

## Read more

| | |
|---|---|
| [docs/data-rules.md](docs/data-rules.md) | What counts as a set, a record or a correction, and what is saved when |
| [docs/memory.md](docs/memory.md) | What the companion may remember, and how it is checked |
| [docs/protocol.md](docs/protocol.md) | Messages between phone and server |

Designed, directed and tested by one person, with AI tools used for planning and for writing the code.
