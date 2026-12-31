# Client protocol, version 1

Status: implemented; used by `backend/client/desktop.py`. Source of truth: `backend/ywc/protocol.py`, `app.py`, `engine.py`.

## HTTP
| Request | Body / query | Reply |
|---|---|---|
| `POST /v1/enroll` | `{code, device_name}` | `{device_id, token, profile_id}`; 403 bad code; 429 after 5 failures a minute |
| `GET`/`PATCH /v1/profile` | `preferred_name?`, `confirm_sets?` (retired, no effect), `preferred_unit?` (`lb`, `kg`, or null for "ask me"), `voice?`, `onboarding?` (`skipped`, `done`) | profile |
| `GET /v1/history` | `exercise`, `scope` (`current`, `previous`, `all`), `session_id?` | history |
| `GET /v1/records`, `/v1/sessions`, `/v1/sessions/{id}/sets` | | lists |
| `DELETE /v1/devices/self` | | revoked |

Personal memory (works outside a call and while memory is off):
| Request | Body / query | Reply |
|---|---|---|
| `GET /v1/memory` | `q?`, `category?` | `{settings {on, followups, count}, consent_version, items[]}` |
| `PATCH /v1/memory/settings` | `on?` (with `consent_version` to switch on), `followups?` | settings; 422 without the current version or while off |
| `PATCH /v1/memory/{id}` | `text` (3-200), `revision` | item; 404, 409 if changed meanwhile, 422 |
| `DELETE /v1/memory/{id}` | `revision` | `{deleted}` |
| `POST /v1/memory/delete-all/request`, `POST /v1/memory/delete-all` | then `{confirm_id}` | `{confirm_id, count}`, `{deleted}`; 409 used, expired or another device's |

An item: `memory_id, category, sensitive, revision, text, edit_text, created_at, updated_at`. Compatible with protocol 1: older clients send no `features` and see nothing new. A newer client needs this server version, because unknown fields are rejected.

All but enroll need `Authorization: Bearer <token>`.

## WebSocket `/v1/calls`
Same header on the handshake. JSON text frames up to 4096 characters; unknown types or fields are rejected; a binary frame closes the socket (1003). Close 4401 = token refused, 4409 = a newer connection took over this call.

Client to server:
| type | fields |
|---|---|
| `hello` (first) | `protocol: 1`, `session_id?` to resume an unended call, `features?` (`"memory"`: without it no memory events and no memory in the call; `"introduction"`: may hear the one-time introduction) |
| `speech.start` | `utterance_id` (stops audio already playing) |
| `speech.partial` | `utterance_id`, `text` (ignored) |
| `utterance.final` | `utterance_id`, `text` ≤500, `endpoint_wait_ms?` |
| `cancel`, `session.end` | |
| `quiet.set`, `mute.set` | `on` |
| `timer.expired`, `timer.cancel` | `timer_id` |

Server to client; every message has `type`, and an increasing `seq` except errors sent before or outside a call:
| type | fields |
|---|---|
| `ready` | `protocol, session_id, resumed, quiet, effort, voice, provider, mock, voice_available, onboarding, sets, running_timers, memory?` |
| `audio.chunk` | `utterance_id, chunk, sample_rate 24000, kind (opener, factual, casual), final, mock, pcm_base64` (PCM16 mono) |
| `audio.stop` | `utterance_id`: flush it |
| `screen` | `utterance_id, text, status (saved, not_saved, question, history, memory, withheld, state, reminder, error), recognized?` (true: the text is a set that was understood and is not saved; the status stays `not_saved` for older apps) |
| `record.updated` | `utterance_id, sets[]` (authoritative, sent only after the commit), `replayed?` (true on a repeat after a reconnect: update the list, show no new card) |
| `turn.done` | `utterance_id, outcome, reason, timing` |
| `timer.started` / `timer.ended` | `timer_id, seconds` / `state` |
| `state` | `quiet, muted, effort (pr, normal, light), thinking?` |
| `memory.updated` | `utterance_id, action (saved, updated), items[]`: after the commit, once; a sensitive item has no `text` |
| `memory.removed` | `memory_ids[]` |
| `memory.state` | `on, followups, count, paused` |
| `memory.confirm` | `utterance_id, action (delete_all, turn_off), confirm_id, count`: show a dialog; valid for 60 s, once, for this device |
| `error` | `code, message, retryable`; `restart_needed`: end the call and start a new one |
| `session.ended` | |

`timing` (ms, null if it did not happen): `endpoint_wait_ms, queue_ms` (waiting for an earlier turn), `tool_ms` (tools and database), `commit_ms` (until saved), `generation_ms, verify_ms, first_audio_ms, total_ms`. Also `model_tool_ms` (the model asks for data) and `model_audio_ms` (its sound starts), both from the arrival of the text, `speech_ms` (length of a checked reply), and `attempts` (a count).

Outcomes: `silent` (handled, nothing to say), `spoken, played, withheld, cut, cancelled, failed, no_reply, duplicate_ignored, ignored_muted, not_addressed, rejected`.

## Recovery
- `running_timers[]`: `timer_id, seconds, created_at, remaining_ms`. A client that still counts a timer keeps its own count; one that forgot it uses `remaining_ms`. A timer that ended more than 2 minutes ago is closed silently. A later `timer.expired` for it, or for any finished timer, changes nothing and says nothing.
- Starting a timer while one runs sends `timer.ended` (`cancelled`) for the old one, once, before `timer.started`.
- A call that nobody returns to within `session_grace_minutes` (30; 1 to 1440 in `config.json`) is ended as of when it was last seen. Unsaved sets and open questions go; committed data stays. A connected call is never ended for being silent: the server notes once a minute that it lives, and also cuts off a revoked device then.
- A second connection for the same call takes over; the first is closed with 4409 and stops working before the second starts.
- **Errors without `seq`** are about the connection, not the call: before `ready`, or for a frame the server could not read. They never move the sequence. Before `ready`, one with `retryable: false` is final: `hello_required` (wrong version), `fixture_only`. `provider_unavailable` is followed by `ready` with `voice_available: false`.
- The profile also returns `voices` and `default_voice`. In `PATCH`, null clears `preferred_unit` and `preferred_name`; for other fields it still means no change.
- Requests over 16 KB, or without a length, get 413.

## Sound check
`ready.mock` is true and `provider` is `sound-check`, so the app may listen. `audio.chunk.mock` is per clip: false means real test sound to play, true means words as bytes. `turn.done` with `not_addressed` also covers the companion's own words coming back through the microphone.

## Client duties
- One new `utterance_id` per utterance; reuse it only to resend after a drop. On the same connection a repeat is ignored; after reconnecting it returns the stored result without writing.
- Play chunks in order; drop an utterance's audio after `audio.stop`; ignore `seq` from an old connection. A timer announcement can arrive during another reply: queue it.
- Own the countdown with a monotonic clock. Send `timer.expired` when it ends (again after reconnect if needed; it is announced once).
- A saved, corrected or record set is shown as a card from `record.updated`; there is no spoken confirmation of saving and no `screen` text for it. After a clarification the set's facts are read back once as `factual` audio. A `not_saved` or `question` text ends with the next `record.updated`, or with the `turn.done` of a later utterance the server heard: a question waits for one utterance only.
- A new utterance replaces the reply before it. Only a set still being recorded is finished first.
- Mute stops capture only; output continues. Quiet is ended only by the user.
- A redelivered `utterance.final` needs no new `speech.start`.
