# Backend data and integrity

Status: implemented and tested with a mock provider. Code: `backend/ywc/`.

## Outcome
Sets are recorded once, correctly or not at all, per profile, and survive restarts.

## Behavior
- A set has exercise, optional weight and unit (both or neither), load basis (`per_hand`, `total`, `unspecified`), optional reps, set number, revision, UTC time. Unknown is stored as null, never zero.
- Profile comes from the device token; session, set number, timestamps, record status and idempotency keys come from the server. Extra tool arguments are rejected.
- A number must have been said, or be "same" as the previous set. A weight needs a unit. If none was said, the profile's preferred unit and the unit this exercise was recorded in must agree on one; otherwise the unit stays unknown and is asked for when saving, or at once if the set could be a record.
- Plans and failed attempts are not sets. Neither are other people's lifts, stories, quotes, hypotheticals or earlier days.
- One utterance writes once (profile, session, utterance, call). A new utterance with identical content is a new set.
- Success is reported only after commit (SQLite, `synchronous=FULL`).
- Records: against earlier sets of the same exercise and load basis, compared in kg (0.05 kg tolerance): only a heavier weight than ever before, at any rep count. The first weight of an exercise counts. Not a record: an unspecified load basis, a missing weight, or the first set counted another way (total instead of per side). Derived on read, so corrections recompute.
- History distinguishes this call from the latest earlier session.

## What gets saved
This replaces asking before saving and reading back every set. `confirm_sets` is still accepted but has no effect.

| Said | Result |
|---|---|
| An ordinary finished set | Kept with the call as a candidate. Not in history, not evidence for records. No question, no notice |
| "Save that", or a report with "save it" | Saved, silently |
| The first weighted set of an exercise | Saved, silently, as a record. A machine is then asked "per side or total?" once |
| Something that would be a record but is not precise: unsure, not clearly finished, or a corrected unsaved set | Asked aloud, "Just to be sure, was it 65 pounds, 8 reps?". "Yes" saves it |
| A clear, certain, comparable new record | Saved, silently, even if not called a record. A claimed record that the data does not support changes nothing |
| A correction | Changes the saved set (same ID) or the candidate, silently. |
| A newly told set that the model sends as a correction | Treated as a new set; the earlier one is not touched |
| "Save that" again | Nothing is written; the screen says it is already saved |
| "Did you save that?" | Answered aloud from the records |

- Candidates (at most 10) live in `sessions.pending`, survive a lost connection, and are deleted when the call ends.
- It asks, briefly, only when it matters: two sets it could mean, a missing unit when saving or on a set that could be a record, how a machine is counted (once), or a correction that could mean several sets. The question waits for the next utterance only. "Save that", the answers to these questions and "did you save that" do not use the voice model.
- Unsure figures: never saved on their own. Asked to save one, it is saved and read back as a best guess; if it would be a record it asks first. An unsure correction cannot create a record. **There is still no "unsure" mark in the stored data.**
- Several identical sets reported together are saved together if they are a record.

## Spoken answers
| Question | Said |
|---|---|
| "What did I lift last time on incline press?" | "60 pounds per hand, 8 and 7 reps." |
| "What did I lift last time?" | "On incline dumbbell press: 60 pounds per hand, 8 and 7 reps." |
| "What is my heaviest incline press?" | "70 pounds per hand, 5 reps." |
| "Did I set a record?" | "No new record. Your heaviest is 70 pounds per hand, 5 reps." |
| No data | "Nothing recorded for deadlift." |

"Per hand", "per side" or "in total" is said unless the name settles it (barbell). The screen always has the full sentence.

## Preferences by voice
"Use kilograms", "Ask me about the unit", "Call me Sam", "Forget my name": stored, then confirmed in a few words. A sentence with a number is always about a set. While the app waits for "pounds or kilograms?", "use pounds" answers that set and changes no preference. Stored sets never change unit. In the very first call the companion says once that it is an AI and asks what to call the user; any other sentence simply goes on.

## Limits
- Load basis: dumbbell per hand, barbell total. For anything else (machines, cables) it asks "per side or total?" after the first saved set, takes only what the user says, and remembers it per exercise. No records until then.
- The "was it said", completed, save-request and intention rules are English keywords tested on fixtures only.
- No deletion of a set, no rename or merge of exercises, no long-term memory.
