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
| "That was squats" about a saved set | The same row gets the other exercise. Asked first if another set could be meant or if the weight counts differently; nothing is written before that. Records and set numbers of both exercises are worked out again |
| A newly told set that the model sends as a correction | Treated as a new set; the earlier one is not touched |
| "Save that" again | Nothing is written; the screen says it is already saved |
| "Did you save that?" | Answered aloud from the records |

- Candidates (at most 10) live in `sessions.pending`, survive a lost connection, and are deleted when the call ends.
- It asks, briefly, only when it matters: two sets it could mean, a missing unit when saving or on a set that could be a record, how a machine is counted (once), or a correction that could mean several sets. The question waits for the next utterance only. "Save that", the answers to these questions and "did you save that" do not use the voice model.
- **A set told in pieces (owner, 2026-12-31; tested with the mock voice):** an unfinished set is kept as values only, and just the missing piece is asked for: "How many reps?", "Which exercise was it?", "Was that incline dumbbell press?". It is dropped after three other utterances. "Never mind" drops it. Once complete, the set is shown and read back once, facts only, and it is still only saved on request or as a clear record.
- **Sound-alike corrections (same status):** 13 to 19 against 30 to 90 ("16" for "60") are asked about: in a correction when the other number is nearer to the old value, in a new set when it is more than twice as near to any of the last sets of that exercise (reps: also to 10). Until answered, nothing is saved and the old value stays.
- **"As before":** a short answer that only points back ("the same with last one", "no change") takes the weight or reps of the set before, in this call. **"Per side or total?"** also accepts its usual mishearings and is asked again, at most twice, after a word that makes no sense.
- **Misheard words:** a name with one sensible meaning is repaired ("binge press", "inclined rest"), only next to another word of a name. A misheard "log it" ("luggage for me", "log get") saves only when a set is waiting. A misheard number is only suggested ("Did you mean 8 reps?") and never used without a yes.
- **The exercise of the moment:** set by a finished set that names it, by a cleared-up question, or by a clear statement ("moving on to squats"). Used for sets without a name, also through rest, chat and a reconnect. Not changed by plans, questions, other people or other days, and never taken from an earlier call. Unclear statements and alternating exercises are asked about. A switch drops an unfinished set but not an unsaved whole one, and does not move the target of a correction.
- Unsure figures: never saved on their own. Asked to save one, it is saved and read back as a best guess; if it would be a record it asks first. An unsure correction cannot create a record. **There is still no "unsure" mark in the stored data.**
- Several identical sets reported together are saved together if they are a record.

## Exercises in no list
Code: `backend/ywc/newnames.py`; stored in the existing table `exercises`, per profile.
| Said | Result |
|---|---|
| "I'm doing good mornings now" | "New exercise, good mornings?" After "yes" it is the current exercise. No set is made |
| "I finished good mornings 95 pounds for 5 reps" | The set waits, the same question, then only what is missing; then the usual saving rules |
| "No, kettlebell swings" | Asks about that name. "No" alone: "Which exercise was it?" |
| "Never mind", another topic, "log it", a question | No name and no set |
| Close to a known name ("hip thrusters", "good mourning") | "Was that hip thrust?" first; after "no" the new name is offered |
| First set without a weight | "What weight, or no weight?" once |
| "Actually, that was good mornings" about a saved set | Name first, then per side or total, then the same row changes |

- A weight or reps alone, with a certain current exercise, starts a set and the other number is asked for. "412 reps" asks "Did you mean 12 reps?".
- One to four plain words, at most 40 letters. Case, hyphens, spaces and plural do not make a second name. A name is data, never a command, and the voice model cannot create one.
- An unconfirmed name is removed when the call ends. A name is workout data and needs no memory consent.
- "Actually it was 100 pounds for 6 reps" corrects the last set; it used to start another one.

## Real workouts
A data folder made with `init --real` holds `PRIVATE.txt`. Code: `backend/ywc/private.py`. There the server starts only with the mock provider and without `--show-heard`, `--sound-check`, `--mock-today`, a fictional profile or memory; outgoing connections, name lookups and voice libraries are refused in the process. `serve --private` refuses any other folder.

## Echo of short words
Four or more played words in a row are ignored until 4 s after the sound. Fewer are ignored only if they began while it was playing; the open question stays open.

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
- No deletion of a set, no rename or merge of exercise names. A set of an earlier call cannot change its exercise by voice.
- A new name is heard only in clear sentences: "I'm doing X now", "I finished X 95 pounds for 5 reps", "new exercise, X", "actually, that was X", or as the answer to "Which exercise was it?". "I finished 20 burpees" (number first, for any exercise) is not understood. Time and distance (planks, walks) are not stored.
