# iOS client

SwiftUI client for the backend in `backend/`. No third-party packages, iOS 17.4 or later. Written on Windows, compiled and tested on a cloud Mac and simulator, **never run on a phone**. Last build: run 7, 46 of 46 unit tests and 7 of 7 touch tests.

## Local checks (Windows CMD, from the repository root)

```bat
backend\.venv\Scripts\python ios\tools\record_fixtures.py
backend\.venv\Scripts\python ios\tools\check_contract.py
backend\.venv\Scripts\python ios\tools\export_cloud.py
```

They record real server messages (mock voice) as test fixtures, check the Swift source against the contract, and build the upload folder `ios\cloud\export` without uploading it. None of them compiles Swift.

## Layout
`WorkoutCompanion\App` source, `WorkoutCompanion\Tests` XCTest, `WorkoutCompanion\UITests` real taps on sample screens, `tools\make_project.py` writes the Xcode project, `cloud\` the manual CI workflow.

## Behavior worth knowing
- Recognized speech is sent only when the server reports the mock voice. A live voice gets no real speech.
- On-device recognition is required; without it the app does not listen.
- A debug build has a "Test line" field as synthetic input. Release builds do not.
- Screens in `-previewScreen setup|preferences|home|menu|call|call-idle|call-speaking|call-muted|call-reconnect|call-memory|call-confirm|memory|memory-off` show labelled sample data, for screenshots. The look was compiled and captured on a cloud simulator.

## Recovery
- **Timers:** the phone counts by itself with a monotonic clock. After it was closed, the server says how much is left. A replaced timer is ended by the server.
- **Calls:** a call nobody returns to within 30 minutes is closed; saved sets and memories stay. Hanging up never reconnects.
- **Unfinished words** are resent only while the app lives. If it is closed first, the next start says that the last words may be missing. The words themselves are never stored.
- **Refusals before a call** (no `seq`) are shown instead of waiting.
- **Voices and the unit "Ask me"** come from and go to the server; an older server simply offers less.

Which voices are female is not known to the server.

## Needs a real phone (BLOCKED)
Signing and launch, on-device recognition, echo from the companion's own voice, the microphone indicator while muted, Bluetooth, lock screen, interruptions, notifications, certificate pinning against the home server. The order is in `docs/device-checklist.md`.
