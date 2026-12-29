# Personal memory between calls

Status: implemented and tested offline with fictional data. Two live tests passed, the second over two calls; the iPhone app compiles.

## Principle
The app understands and stores; the model only proposes and reads aloud. What is not clearly understood is not kept.

## Consent
- Off for every profile, old and new. Switched on by a tap with the explanation (version 1), or by voice: "Turn on memory" is answered with a question, and only a clear "yes" counts.
- Nothing said before consent is kept, also not when it is sent again after a reconnect. Turning off stops saving and use at once; what is stored stays, unused, until a tap deletes it. Turning on again never revives follow-ups.
- A client that does not declare the `memory` feature gets no memory in its calls.

## What is kept
| Category | Example said | Stored and worded as |
|---|---|---|
| event | "I have an interview on Wednesday." | You have an interview on Wednesday, December 30. |
| person | "Alex is my coworker." | Alex is your coworker. |
| preference | "I can't stand horror movies." | You do not like horror movies. |
| goal | "I want to learn Spanish." | On December 28 you said you want to learn Spanish. |
| feeling | "I'm so tired today." | On December 28 you said you were tired. |
| note (only on request) | "Remember that I have asthma." | On December 28 you said: you have asthma. |

**Automatically**, only if all of this holds: consent, not paused; the model proposes it with the user's exact words, the right category and "not sensitive"; the app reads the same fact from the user's words; the app's own rules see nothing sensitive or uncertain in the whole utterance; no question, quote, story, condition, hedge or retraction; and every open word is on a list of everyday subjects (food, music, films, sports, languages...). Otherwise nothing is kept and nothing is asked.

**On request** ("Remember that..."): one short sentence starting with "I", "My" or a name. Sensitive things only this way. "Remember that" about something sensitive is read back first. Passwords, account numbers, addresses and orders to the companion are refused.

## Changes over time
- The same subject with a newer value replaces the old one (same ID, higher revision, old text not kept). "My interview got moved" and "That's wrong, Alex is..." are clear; "I have an interview on Friday" next to an existing one is not, so one short question follows the reply.
- Dates are stored with their doubt. "Next Wednesday" said on a Monday could mean two days, so the original words are kept. After the date: "I do not know how it went." Nothing expires.

## Asking and speaking
- Only a question about the memory brings one up: at most 3 facts, sensitive ones only if named. No match: "I have nothing saved about that."
- The reply is held, recognized on the PC and compared with a closed list of wordings per fact. One retry with the app's sentence, then "Not spoken" with the text on screen. Correct wordings outside the list are refused too.
- Likes and dislikes on the everyday list may shape a joke, story or recommendation. The voice service gets a wish for that reply, not a statement about the user.
- Once a stored fact was spoken in a call, later chat in that call is held and checked before it plays.

## Follow-ups (separate switch, off)
One question about a dated, non-sensitive event (up to 14 days past or 2 days ahead), after a greeting. Once per call, once per memory; never while quiet, muted, resting, after a set was mentioned or on a PR day. If the check fails, nothing is said or shown. Speaking first cancels it.

## Voice requests
| Said | Result |
|---|---|
| "Don't remember that." | The last thing said is not kept, and never comes back from a repeat |
| "Forget that." / "Forget about Alex." | Deletes one memory; asks if several fit |
| "Don't remember anything else today." | Pauses saving for this call |
| "Don't remember anything from this call." | Pauses, then asks about what was already kept |
| "You can remember things again." | Resumes; not a way around consent |
| "Turn off memory." | Off at once; a dialog offers to delete the rest |
| "Forget everything about me." | Opens a dialog. Only a tap deletes; workouts stay; memory stays on |

## After a change
Before a memory enters a prompt, before a retry and right before playback, the app checks that it still exists unchanged and that memory is on. A change stops audio already sent. If the voice service was told something that is gone and cannot forget it (Gemini), chat stops for that call with a request to call again; sets, corrections and history keep working. No new connection is opened by itself, and nothing is promised about the provider's own copies.

## Data
Migration `005_memory.sql`: `memories` (profile, category, subject, small structured fact, sensitive, source, session and utterance IDs, local date said, event range, revision, times) and `memory_ops` (IDs only, for repeats; deleted when the call ends). No utterance text, no audio. SQLite overwrites deleted content. Code: `memory_text.py` (reading), `memory.py` (storage), `memory_speech.py` (wording and check), `memory_call.py` (one call).

## Limits
- English word rules, tested on fictional lines. They will miss facts, and no finite list proves that nothing wrong is ever kept.
- Names must be recognized with a capital letter and spelled the same way later.
- One person per name unless the user says they are different.
