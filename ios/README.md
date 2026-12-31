# iOS client

SwiftUI client for the backend in `backend/`. No third-party packages, iOS 17.4 or later. Written on Windows, compiled and tested on a cloud Mac and simulator, first used on an iPhone on 2026-12-31. Last build: run 9, with a package for installing; 53 of 55 unit tests passed, 1 failed (fixed since, not built), 1 skipped; the touch tests did not run. Changed since and **not compiled**: the pause rule, a few more gym sentences and the shown reason when gym words are off. Last fully passed build: run 8, 46 unit and 7 touch tests.

## Local checks (Windows CMD, from the repository root)

```bat
backend\.venv\Scripts\python ios\tools\record_fixtures.py
backend\.venv\Scripts\python ios\tools\check_contract.py
backend\.venv\Scripts\python ios\tools\export_cloud.py
```

After a cloud build, `ios\tools\inspect_ipa.py FILE` checks the downloaded unsigned package (`cloud\package.sh` makes it).

The first three record real server messages (mock voice) as test fixtures, check the Swift source against the contract, and build the upload folder `ios\cloud\export` without uploading it. None of them compiles Swift.

## Layout
`WorkoutCompanion\App` source, `WorkoutCompanion\Tests` XCTest, `WorkoutCompanion\UITests` real taps on sample screens, `tools\make_project.py` writes the Xcode project, `cloud\` the manual CI workflow.

## Behavior worth knowing
- Recognized speech is sent only when the server reports the mock voice. A live voice gets no real speech.
- On-device recognition is required; without it the app does not listen.
- `GymWords.swift` teaches the phone's recognizer general gym sentences (Apple's custom language model, made on the phone, in the caches folder). Change `GymPhrases.version` when the sentences change. Nothing depends on it.
- A debug build has a "Test line" field as synthetic input. Release builds do not.
- Screens in `-previewScreen setup|preferences|home|menu|call|call-idle|call-speaking|call-muted|call-reconnect|call-memory|call-recognized|call-confirm|memory|memory-off` show labelled sample data, for screenshots. The look was compiled and captured on a cloud simulator.

## Recovery
- **Timers:** the phone counts by itself with a monotonic clock. After it was closed, the server says how much is left. A replaced timer is ended by the server.
- **Calls:** a call nobody returns to within 30 minutes is closed; saved sets and memories stay. Hanging up never reconnects.
- **Unfinished words** are resent only while the app lives. If it is closed first, the next start says that the last words may be missing. The words themselves are never stored.
- **Refusals before a call** (no `seq`) are shown instead of waiting.
- **Voices and the unit "Ask me"** come from and go to the server; an older server simply offers less.

Which voices are female is not known to the server.

## Needs a real phone
Done on one iPhone with build 9 and offline test voices, confirmed by the owner (2026-12-31): signing and launch, on-device recognition, pinning and a refused wrong certificate, speaker, echo, interruptions, mute, Bluetooth, lock screen, rest notifications, reconnect, VoiceOver, largest text, Reduce Motion. Open: the 7-day refresh, a live voice, real workouts, gym noise.
