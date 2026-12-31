"""FastAPI application: enrolment, read-only history, settings and the call socket."""
import asyncio
import contextlib
import json
import re
import time

from fastapi import FastAPI, Header, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from . import auth, protocol
from . import db as database
from . import sessions as lifecycle
from .engine import Call, DiskClips
from .memory import CATEGORIES, CONSENT_VERSION, Confirmations, Memories, MemoryError_, local_now
from .records import Records, Rejected

DEFAULT_VOICE = "Kore"
VOICES = ("Kore", "Aoede", "Leda", "Zephyr")  # the provider's names; how they sound is a matter of taste
ENROLL_FAILURES_PER_MINUTE = 5
MAX_BODY = 16384
CLEARABLE = ("preferred_unit", "preferred_name")  # null clears these; for anything else null still means "no change"


class EnrollBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    code: str = Field(min_length=6, max_length=20)
    device_name: str = Field(min_length=1, max_length=60)


class ProfileBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    preferred_name: str | None = Field(None, max_length=60)
    voice: str | None = None
    confirm_sets: bool | None = None  # retired; still accepted, no effect
    preferred_unit: str | None = Field(None, pattern="^(lb|kg)$")
    onboarding: str | None = Field(None, pattern="^(skipped|done)$")


class MemorySettings(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    on: bool | None = None
    consent_version: int | None = None  # required to switch on: which explanation the user saw
    followups: bool | None = None


class MemoryEdit(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    text: str = Field(max_length=300)
    revision: int


class DeleteAll(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    confirm_id: str = Field(max_length=60)


def create_app(db_path, provider_factory, live_texts=None, clip_dir=None, clock=local_now, grace_minutes=lifecycle.GRACE_MINUTES, heartbeat_s=lifecycle.HEARTBEAT_S, memory_allowed=True):
    """provider_factory(voice) -> Provider. live_texts limits what a live provider may be sent."""
    database.migrate(db_path)
    app = FastAPI(title="Your Workout Companion", docs_url=None, redoc_url=None, openapi_url=None)
    failures, active, clips = [], {}, {}
    tickets, calls_of, first_heard = Confirmations(), {}, {}

    def close_abandoned(db):
        for session_id in lifecycle.expire(db, active, grace_minutes):
            for key in [k for k in first_heard if k[0] == session_id]:
                del first_heard[key]

    db = database.connect(db_path)  # calls left over from before this server started
    try:
        close_abandoned(db)
    finally:
        db.close()

    @app.middleware("http")
    async def limit_body(request, forward):
        length = request.headers.get("content-length")
        if "transfer-encoding" in request.headers or length and (not length.isdigit() or int(length) > MAX_BODY):
            return JSONResponse({"detail": "request too large"}, 413)
        return await forward(request)

    # Handlers are async so one connection is only ever used from the event loop's thread.
    @app.post("/v1/enroll")
    async def enroll(body: EnrollBody):
        recent = [t for t in failures if t > time.monotonic() - 60]
        failures[:] = recent
        if len(recent) >= ENROLL_FAILURES_PER_MINUTE:
            raise HTTPException(429, "too many attempts; wait a minute")
        db = database.connect(db_path)
        try:
            result = auth.enroll(db, body.code, body.device_name)
        finally:
            db.close()
        if not result:
            failures.append(time.monotonic())
            raise HTTPException(403, "that code is wrong, used or expired")
        return result

    def query(work):
        db = database.connect(db_path)
        try:
            return work(db)
        except Rejected as error:
            raise HTTPException(422, str(error)) from None
        finally:
            db.close()

    def authorized(authorization):
        row = query(lambda db: auth.device_for(db, authorization))
        if not row:
            raise HTTPException(401, "unknown or revoked device")
        return dict(row)

    def profile_of(db, profile_id):
        row = db.execute("SELECT preferred_name, voice, onboarding, preferred_unit, confirm_sets FROM profiles WHERE id=?", (profile_id,)).fetchone()
        return {**dict(row), "voices": list(VOICES), "default_voice": DEFAULT_VOICE}

    @app.get("/v1/profile")
    async def get_profile(authorization: str = Header(None)):
        who = authorized(authorization)
        return query(lambda db: profile_of(db, who["profile_id"]))

    @app.patch("/v1/profile")
    async def patch_profile(body: ProfileBody, authorization: str = Header(None)):
        who = authorized(authorization)
        changes = {k: v for k, v in body.model_dump(exclude_unset=True).items() if v is not None or k in CLEARABLE}
        if "voice" in changes and changes["voice"] not in VOICES:
            raise HTTPException(422, f"voice must be one of {', '.join(VOICES)}")

        def apply(db):
            if changes.get("preferred_name"):
                db.execute("UPDATE profiles SET fixture_only=0 WHERE id=?", (who["profile_id"],))  # a typed name is never sent to a live service
            for column, value in changes.items():  # column names come from the model above
                db.execute(f"UPDATE profiles SET {column}=? WHERE id=?", (value, who["profile_id"]))
            return profile_of(db, who["profile_id"])
        return query(apply)

    # personal memory: works outside a call and while memory is off, so it can always be inspected and deleted
    def memory(profile_id, work):
        def run(db):
            try:
                return work(Memories(db, profile_id, clock))
            except MemoryError_ as error:
                raise HTTPException({"not_found": 404, "changed": 409}.get(error.code, 422), str(error)) from None
        return query(run)

    async def tell_calls(profile_id, ids, settings=False, removed=False):
        """A change on the memory page reaches a running call before it can say something outdated."""
        for call in list(calls_of.get(profile_id, ())):
            await call.memory.changed(ids, settings)
            if removed and ids:
                await call.send("memory.removed", memory_ids=list(ids))

    @app.get("/v1/memory")
    async def list_memory(q: str = "", category: str = "", authorization: str = Header(None)):
        who = authorized(authorization)
        if category and category not in CATEGORIES:
            raise HTTPException(422, "unknown category")
        return memory(who["profile_id"], lambda m: {"settings": m.public_settings(), "consent_version": CONSENT_VERSION, "items": m.listing(q[:100], category or None)})

    @app.patch("/v1/memory/settings")
    async def memory_settings(body: MemorySettings, authorization: str = Header(None)):
        who = authorized(authorization)
        if body.on and not memory_allowed:
            raise HTTPException(403, "personal memory is off on this server")
        if body.on and body.consent_version != CONSENT_VERSION:
            raise HTTPException(422, "show the current explanation first")

        def apply(m):
            ids = [i["id"] for i in m._rows()] if body.on is False else []
            if body.on is not None:
                m.switch(body.on)
            if body.followups is not None:
                m.set_followups(body.followups)
            return ids, m.public_settings()
        ids, settings = memory(who["profile_id"], apply)
        await tell_calls(who["profile_id"], ids, settings=True)
        return settings

    @app.patch("/v1/memory/{memory_id}")
    async def edit_memory(memory_id: int, body: MemoryEdit, authorization: str = Header(None)):
        who = authorized(authorization)

        def apply(m):
            item = m.edit(memory_id, body.text, body.revision)
            m.db.execute("UPDATE profiles SET fixture_only=0 WHERE id=?", (who["profile_id"],))  # typed text is never sent to a live service
            return m.describe(item)
        item = memory(who["profile_id"], apply)
        await tell_calls(who["profile_id"], [memory_id])
        return item

    @app.delete("/v1/memory/{memory_id}")
    async def delete_memory(memory_id: int, revision: int, authorization: str = Header(None)):
        who = authorized(authorization)
        if not memory(who["profile_id"], lambda m: m.delete(memory_id, revision)):
            raise HTTPException(404, "that memory is gone")
        await tell_calls(who["profile_id"], [memory_id], settings=True, removed=True)
        return {"deleted": 1}

    @app.post("/v1/memory/delete-all/request")
    async def request_delete_all(authorization: str = Header(None)):
        who = authorized(authorization)
        return {"confirm_id": tickets.ask(who["profile_id"], who["id"]), "count": memory(who["profile_id"], lambda m: m.count())}

    @app.post("/v1/memory/delete-all")
    async def delete_all(body: DeleteAll, authorization: str = Header(None)):
        who = authorized(authorization)
        if not tickets.use(body.confirm_id, who["profile_id"], who["id"]):
            raise HTTPException(409, "that confirmation is used or expired")
        ids = memory(who["profile_id"], lambda m: m.delete_all())
        await tell_calls(who["profile_id"], ids, settings=True, removed=True)
        return {"deleted": len(ids)}

    @app.get("/v1/history")
    async def history(exercise: str, scope: str = "all", session_id: str = "", authorization: str = Header(None)):
        who = authorized(authorization)
        return query(lambda db: Records(db, who["profile_id"]).history(session_id, exercise, scope))

    @app.get("/v1/records")
    async def records(authorization: str = Header(None)):
        who = authorized(authorization)
        return {"records": query(lambda db: Records(db, who["profile_id"]).records_held())}

    @app.get("/v1/sessions")
    async def sessions(authorization: str = Header(None)):
        who = authorized(authorization)
        return {"sessions": query(lambda db: [dict(r) for r in db.execute(
            "SELECT x.id, x.started_at, x.ended_at, COUNT(s.id) AS sets FROM sessions x LEFT JOIN sets s ON s.session_id=x.id "
            "WHERE x.profile_id=? GROUP BY x.id ORDER BY x.started_at DESC LIMIT 100", (who["profile_id"],))])}

    @app.get("/v1/sessions/{session_id}/sets")
    async def session_sets(session_id: str, authorization: str = Header(None)):
        who = authorized(authorization)
        return {"sets": query(lambda db: Records(db, who["profile_id"]).session_sets(session_id))}

    @app.delete("/v1/devices/self")
    async def revoke_self(authorization: str = Header(None)):
        who = authorized(authorization)
        query(lambda db: auth.revoke(db, who["id"]))
        return {"revoked": True}

    async def stay_alive(db, socket, device_id, session_id):
        """While connected: remember that the call lives, and end it if the device is revoked."""
        while True:
            await asyncio.sleep(heartbeat_s)
            lifecycle.seen(db, session_id)
            if not db.execute("SELECT 1 FROM devices WHERE id=? AND revoked_at IS NULL", (device_id,)).fetchone():
                await socket.close(code=4401)
                return

    @app.websocket("/v1/calls")
    async def calls(socket: WebSocket):
        db = database.connect(db_path)
        who = auth.device_for(db, socket.headers.get("authorization"))
        if not who:
            db.close()
            return await socket.close(code=4401)  # refused before the handshake completes
        await socket.accept()
        call = session_id = provider = pulse = None
        lock = asyncio.Lock()

        async def send(message):
            async with lock:
                with contextlib.suppress(RuntimeError, WebSocketDisconnect):
                    await socket.send_text(json.dumps(message))

        async def refuse(code, message):
            await send({"type": "error", "code": code, "message": message, "retryable": False})

        try:
            while True:
                frame = await socket.receive()
                if frame["type"] == "websocket.disconnect":
                    break
                if frame.get("text") is None:
                    await socket.close(code=1003)  # no binary frames: raw audio has no way in
                    break
                if len(frame["text"]) > protocol.MAX_FRAME:
                    await socket.close(code=1009)
                    break
                if not db.execute("SELECT 1 FROM devices WHERE id=? AND revoked_at IS NULL", (who["id"],)).fetchone():
                    await socket.close(code=4401)
                    break
                try:
                    message = protocol.CLIENT.validate_json(frame["text"])
                except ValidationError:
                    await refuse("bad_message", "unknown type or fields")
                    continue
                kind = message.type
                if call is None:
                    if kind != "hello" or message.protocol != protocol.VERSION:
                        await refuse("hello_required", f"send hello with protocol {protocol.VERSION} first")
                        continue
                    profile = db.execute("SELECT * FROM profiles WHERE id=?", (who["profile_id"],)).fetchone()
                    if live_texts is not None and not profile["fixture_only"]:
                        await refuse("fixture_only", "this profile has non-fixture data and cannot be used live")
                        continue
                    close_abandoned(db)
                    session_id, resumed = lifecycle.open_session(db, who["profile_id"], message.session_id)
                    previous = active.get(session_id)
                    active[session_id] = [socket, None]
                    if previous:  # the newest connection owns the call; the older one stops working before this one starts
                        with contextlib.suppress(Exception):
                            await previous[0].close(code=4409)
                        if previous[1]:
                            await previous[1].stop()
                    pulse = asyncio.create_task(stay_alive(db, socket, who["id"], session_id))
                    provider = provider_factory(profile["voice"])
                    cache = (provider.name, profile["voice"])
                    if cache not in clips:
                        clips[cache] = DiskClips(clip_dir, profile["voice"]) if clip_dir else {}
                    known = memory_allowed and message.features and (Memories(db, who["profile_id"], clock), lambda: tickets.ask(who["profile_id"], who["id"]))
                    call = Call(db, who["profile_id"], session_id, provider, send, clips[cache], live_texts, known or None, first_heard)
                    if call.memory:
                        calls_of.setdefault(who["profile_id"], set()).add(call)
                        provider.allow_memory = call.memory.store.settings()["on"]
                    active[session_id][1] = call
                    provider.exercises = call.ops.records.exercise_names
                    name = profile["preferred_name"] or ""
                    if re.fullmatch(r"[^\W\d_][\w '.-]{0,40}", name):  # a name, not an instruction
                        provider.notes = f"The user likes to be called {name}. Use the name rarely."
                    try:
                        await provider.open()
                        await call.prepare()
                        available = True
                    except Exception as error:
                        available = False
                        await send({"type": "error", "code": "provider_unavailable", "message": type(error).__name__, "retryable": True})
                    running = call.ops.running_timers()
                    await call.send("ready", protocol=protocol.VERSION, session_id=session_id, resumed=resumed, quiet=call.quiet, effort=call.effort,
                                    voice=profile["voice"], provider=provider.name, mock=provider.mock, voice_available=available,
                                    onboarding=profile["onboarding"], sets=call.ops.records.session_sets(session_id), running_timers=running,
                                    **({"memory": call.memory.state()} if call.memory else {}))
                    if "introduction" in message.features and available and not resumed:
                        await call.introduce()
                elif kind == "speech.start":
                    await call.speech_start(message.utterance_id)
                elif kind == "utterance.final":
                    await call.utterance(message.utterance_id, message.text, message.endpoint_wait_ms)
                elif kind == "cancel":
                    await call.cancel()
                elif kind == "quiet.set":
                    await call.set_quiet(message.on)
                elif kind == "mute.set":
                    await call.mute(message.on)
                elif kind == "timer.expired":
                    await call.timer_expired(message.timer_id)
                elif kind == "timer.cancel":
                    await call.timer_cancel(message.timer_id)
                elif kind == "session.end":
                    await call.cancel()
                    lifecycle.close(db, session_id)
                    for key in [k for k in first_heard if k[0] == session_id]:
                        del first_heard[key]
                    await call.send("session.ended", session_id=session_id)
                    break
        except WebSocketDisconnect:
            pass
        finally:
            if pulse:
                pulse.cancel()
            if call:
                calls_of.get(who["profile_id"], set()).discard(call)
                await call.stop()
            if provider:
                with contextlib.suppress(Exception):
                    await provider.close()
            if session_id and active.get(session_id, [None])[0] is socket:
                lifecycle.seen(db, session_id)  # the grace period starts now
                del active[session_id]
            db.close()
            with contextlib.suppress(Exception):
                await socket.close()

    return app
