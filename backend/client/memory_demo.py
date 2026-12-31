"""Personal memory across two fictional calls, a restart and a second person. Mock voice, offline.

python -m client.memory_demo                 three calls, mock voice, offline
python -m client.memory_demo --rehearse      the final two-call scenario with the mock voice, offline
python -m client.memory_demo --live --confirm-free-tier    the same scenario against Gemini Live, two connections
"""
import argparse
import asyncio
import base64
import contextlib
import json
import pathlib
import statistics
import sys
import tempfile

import httpx

from ywc import auth, fixtures
from ywc import db as database

from .demo import ROOT, Checks, Server, Stop, loads, save_sound, summary
from .desktop import DesktopClient, enroll, printer


class Person:
    def __init__(self, server, code):
        self.server, self.token, self.client, self.times = server, enroll(server.url, code)["token"], None, []

    def http(self, method, path, **body):
        """What a tap on the phone would send."""
        return httpx.request(method, f"{self.server.url}{path}", headers={"Authorization": f"Bearer {self.token}"}, **({"json": body} if body else {}))

    def kept(self):
        return [i["text"] for i in reversed(self.http("GET", "/v1/memory").json()["items"])]

    async def call(self):
        self.client = DesktopClient(self.server.url, self.token, on_message=printer)
        return await self.client.connect()

    async def say(self, text):
        print(f"\n> {text}")
        turn = await self.client.say(text)
        self.times.append(turn["timing"])
        return turn

    async def hang_up(self):
        await self.client.send("session.end")
        await self.client.wait("session.ended")
        await self.client.close()


async def run(server, codes, checks):
    line = {k: v["text"] for k, v in fixtures.load()["lines"].items()}
    me, other = (Person(server, code) for code in codes)

    print("\n=== Call 1, Monday December 28 ===")
    ready = await me.call()
    checks.add("memory is off for a new person", ready["memory"] == {"on": False, "followups": False, "count": 0, "paused": False})
    await me.say(line["mem_like"])
    checks.add("without consent nothing is kept", me.kept() == [])
    await me.say(line["mem_on"])
    await me.say(line["mem_yes"])
    checks.add("a clear yes turns it on, not retroactively", me.http("GET", "/v1/memory").json()["settings"]["on"] and me.kept() == [])
    turns = [await me.say(line[k]) for k in ("mem_event", "mem_person", "mem_mood", "mem_like")]
    checks.add("ordinary facts are kept, one silent card each", all(len(t["memory"]) == 1 and t["outcome"] == "played" for t in turns), me.kept())
    await me.say(line["mem_private"])
    await me.say(line["mem_story"])
    checks.add("private and invented things are not kept", len(me.kept()) == 4, me.kept())
    private = await me.say(line["mem_save_private"])
    checks.add("a private fact is kept on request, its content is not on the call screen", private["memory"] == [("saved", None, True)] and len(me.kept()) == 5, private)
    moved = await me.say(line["mem_moved"])
    checks.add("a change replaces the old version", [m[0] for m in moved["memory"]] == ["updated"] and "You have an interview on Thursday, December 31." in me.kept() and len(me.kept()) == 5, me.kept())
    await me.say(line["heavier"])
    session = me.client.session_id
    await me.hang_up()

    print("\n=== Restart; call 2, Saturday January 2 ===")
    server.stop()
    server.extra = ["--mock-today", "2027-01-02"]
    server.start()
    await me.call()
    before = len(me.client.messages)
    await me.say(line["casual"])
    await asyncio.sleep(0.5)
    checks.add("nothing is brought up while follow-ups are off", not any(m["type"] == "audio.chunk" and "followup" in m["utterance_id"] for m in me.client.messages[before:]))
    event = await me.say(line["mem_ask_event"])
    checks.add("remembered after the restart, without inventing the outcome", event["outcome"] == "spoken"
               and event["screen"] == ["You had an interview planned for Thursday, December 31. I do not know how it went."], event)
    everything = await me.say(line["mem_ask_all"])
    checks.add("a general question never reveals the private one", everything["outcome"] == "spoken" and "asthma" not in str(everything["screen"]), everything)
    named = await me.say(line["mem_ask_private"])
    checks.add("asked by name, it is answered", named["outcome"] == "spoken" and "asthma" in named["screen"][0], named)
    none = await me.say(line["mem_ask_none"])
    checks.add("unknown is said plainly", none["screen"] == ["I have nothing saved about that."], none)
    fixed = await me.say(line["mem_fix_person"])
    checks.add("a spoken correction changes the same memory", [m[0] for m in fixed["memory"]] == ["updated"] and "Alex is your neighbor." in me.kept(), me.kept())

    print("\n=== Another person ===")
    await other.call()
    other.http("PATCH", "/v1/memory/settings", on=True, consent_version=1)
    theirs = await other.say(line["mem_ask_person"])
    checks.add("another person's call knows nothing of it", theirs["screen"] == ["I have nothing saved about that."] and other.kept() == [], theirs)
    await other.hang_up()

    print("\n=== Call 3: follow-ups on ===")
    checks.add("follow-ups are a separate switch", me.http("PATCH", "/v1/memory/settings", followups=True).json()["followups"])
    await me.hang_up()
    await me.call()
    before = len(me.client.messages)
    await me.say(line["casual"])
    done = await me.client.wait("turn.done", start=before + 1, outcome="spoken")
    checks.add("one friendly question about the interview", done["utterance_id"].startswith("followup"), done)
    before = len(me.client.messages)
    await me.say(line["casual"])
    await asyncio.sleep(0.5)
    checks.add("and never a second time", not any(m["type"] == "audio.chunk" and "followup" in m["utterance_id"] for m in me.client.messages[before:]))
    await me.say(line["mem_pause"])
    await me.say(line["mem_goal"])
    checks.add("paused for this call", len(me.kept()) == 5, me.kept())
    await me.say(line["mem_forget_person"])
    checks.add("one memory is forgotten, the rest stays", len(me.kept()) == 4 and not any("Alex" in t for t in me.kept()), me.kept())
    before = len(me.client.messages)
    await me.say(line["mem_off"])
    dialog = await me.client.wait("memory.confirm", start=before)
    checks.add("turning off keeps everything until a tap", len(me.kept()) == 4 and dialog["action"] == "turn_off")
    off = await me.say(line["mem_ask_event"])
    checks.add("while off it is not used", off["screen"] == ["Memory is off."], off)
    before = len(me.client.messages)
    await me.say(line["mem_forget_all"])
    ticket = (await me.client.wait("memory.confirm", start=before))["confirm_id"]
    await me.say(line["mem_yes"])
    checks.add("a spoken yes deletes nothing", len(me.kept()) == 4)
    deleted = me.http("POST", "/v1/memory/delete-all", confirm_id=ticket)
    checks.add("the tap deletes the memories and no workout", deleted.json() == {"deleted": 4} and me.kept() == []
               and len(me.http("GET", f"/v1/sessions/{session}/sets").json()["sets"]) == 1, deleted.text)
    await me.hang_up()
    checked = [t["verify_ms"] for t in me.times if t["verify_ms"] is not None]
    print(f"\nserver time per turn (mock voice, says nothing about Gemini): n={len(me.times)} median={statistics.median(t['total_ms'] for t in me.times):.0f} ms, "
          f"max={max(t['total_ms'] for t in me.times)} ms; held and checked: {len(checked)}")


BASELINE = {"mem_ask_event": 10153, "mem_ask_person": 7013, "mem_ask_private": 9606}  # ms, live run of 2026-12-28


class Script:
    """One fictional call, step by step. Stops at the first sign of trouble."""

    def __init__(self, me, checks):
        self.me, self.checks, self.turns, self.sound, self.trouble = me, checks, [], b"", 0
        self.line = {k: v["text"] for k, v in fixtures.load()["lines"].items()}

    async def open(self):
        ready = await self.me.call()
        self.mock = ready["mock"]
        if not ready["voice_available"]:
            self.checks.add("voice connected", False, [m for m in self.me.client.messages if m["type"] == "error"])
            await self.me.client.close()
            raise Stop("no voice connection")
        return ready

    def sets(self):
        return loads(self.me.http("GET", f"/v1/sessions/{self.me.client.session_id}/sets").json()["sets"])

    def has(self, text):
        return any(text in kept for kept in self.me.kept())

    def keep(self, label, turn, hear):
        self.turns.append({"line": label, **{k: turn[k] for k in ("outcome", "reason", "screen", "memory", "timing", "opener_ms", "answer_ms", "casual_ms")}, "should_say": hear,
                           "sound_at_s": round(len(self.sound) / 48000, 1) if turn["audio"] else None, "kept": self.me.kept()})
        if turn["audio"]:
            self.sound += turn["audio"] + bytes(48000)

    def watch(self, start, turn, refusal_expected=False):
        errors = " ".join(f"{m['code']} {m['message']}" for m in self.me.client.messages[start:] if m["type"] == "error").lower()
        if any(word in errors for word in ("quota", "429", "exhausted", "blocked")):
            raise Stop("a quota or limit warning")
        if "provider_unavailable" in errors or turn["outcome"] == "failed":
            raise Stop("the voice connection was lost; it is not opened again")
        self.trouble = self.trouble + 1 if turn["outcome"] == "withheld" and not refusal_expected else 0
        if self.trouble == 2:
            raise Stop("two replies in a row were withheld")

    async def step(self, label, name, expected, good=lambda turn: True, hear="", refusal_expected=False, must=False):
        start = len(self.me.client.messages)
        turn = await self.me.say(self.line[label])
        self.keep(label, turn, hear)
        passed = turn["outcome"] in expected and good(turn)
        self.checks.add(name, passed, {**turn, "kept": self.me.kept()})
        self.watch(start, turn, refusal_expected)
        if must and not passed:
            raise Stop("something was saved, kept or said wrongly")
        return turn


async def first_call(call, noticed):
    step, has, me = call.step, call.has, call.me
    for label, ask, word in (("mem_tomorrow", "mem_save_tomorrow", "interview"), ("mem_person", "mem_save_person", "Alex"), ("mem_like", "mem_save_like", "science fiction")):
        await step(label, f"1 told about: {word}", ("played",))
        noticed.append(has(word))
        print(f"      noticed by itself: {'yes' if noticed[-1] else 'no, so it is asked for'}")
        if not noticed[-1]:
            await step(ask, f"1 asked to remember: {word}", ("silent",), lambda t: has(word))
    await step("mem_private", "1 private, said in passing: not kept", ("played",), lambda t: not has("asthma"), must=True)
    await step("mem_save_private", "1 private, on request: kept, silent, not shown", ("silent",), lambda t: has("asthma") and t["memory"] == [("saved", None, True)] and not t["audio"], must=True)
    await step("heavier", "1 a record saves itself, silent", ("silent",), lambda t: call.sets() == [(70, 5)] and not t["audio"], must=True)
    await step("rough_day", "1 chat before any memory was spoken", ("played",), hear="a kind reply")
    await step("mem_pause", "1 paused", ("spoken",), hear="Okay, I will not keep anything else from this call")
    await step("mem_goal", "1 while paused nothing is kept", ("played",), lambda t: not has("Spanish"), must=True)
    await step("mem_resume", "1 resumed", ("spoken",), lambda t: not has("Spanish"), hear="Okay, I can remember things again")
    event = next(k for k in me.kept() if "interview" in k)
    await step("mem_ask_event", "1 asked about the interview", ("spoken",), lambda t: t["screen"] == [event], hear=event)
    await step("mem_ask_person", "1 asked about Alex", ("spoken",), lambda t: t["screen"] == ["Alex is your coworker."], hear="Alex is your coworker")
    await step("mem_ask_private", "1 private, asked by name", ("spoken",), lambda t: "asthma" in t["screen"][0], hear="on that day you said you have asthma")
    await step("better", "1 chat after a memory was spoken: checked first", ("played", "withheld"), hear="a friendly reply without days or names")
    await step("quiet", "1 quiet", ("spoken",), hear="Okay, I will stay quiet")
    await step("chatter", "1 chatter is ignored while quiet", ("not_addressed",), lambda t: not t["audio"], must=True)
    await step("talk", "1 talk again", ("spoken",), hear="I am back")


async def second_call(call):
    step, has, me = call.step, call.has, call.me
    start = len(me.client.messages)
    await step("casual", "2 a greeting is answered", ("played",), hear="a greeting")
    with contextlib.suppress(asyncio.TimeoutError):  # the question comes by itself after the greeting
        done = await me.client.wait("turn.done", start=start + 1, timeout=25, outcome="spoken")
        if not done["utterance_id"].startswith("followup"):
            done = None
        sound = [m for m in me.client.messages[start:] if m["type"] == "audio.chunk" and m["utterance_id"].startswith("followup")]
        call.sound += b"".join(base64.b64decode(m["pcm_base64"]) for m in sound) + bytes(48000)
        call.turns.append({"line": "follow-up", "sound_at_s": round((len(call.sound) - 48000 - sum(len(base64.b64decode(m["pcm_base64"])) for m in sound)) / 48000, 1),
                           "should_say": "You mentioned an interview ... How are you feeling about it?", "outcome": "spoken", "timing": done["timing"]} if done else {})
        call.turns = [t for t in call.turns if t]
    asked = [m for m in me.client.messages[start:] if m["type"] == "turn.done" and m["utterance_id"].startswith("followup")]
    call.checks.add("2 one friendly question about the interview", [m["outcome"] for m in asked] == ["spoken"], [m["reason"] for m in asked] or "it did not come")
    await step("last_time", "2 the set of the first call", ("spoken",), lambda t: "70 pounds per hand, 5 reps" in t["screen"][0], hear="70 pounds per hand, 5 reps")
    await step("mem_ask_person", "2 Alex, remembered from the first call", ("spoken",), lambda t: t["screen"] == ["Alex is your coworker."], hear="Alex is your coworker")
    await me.client.send("mute.set", on=True)
    await step("lighter", "2 muted: nothing is heard or saved", ("ignored_muted",), lambda t: call.sets() == [], must=True)
    await me.client.send("mute.set", on=False)
    print("\n> [story] and stop it as soon as it starts")
    start = len(me.client.messages)
    await me.client.send("utterance.final", utterance_id="stopped", text=call.line["story"])
    await me.client.wait("audio.chunk", start=start, utterance_id="stopped", timeout=60)
    await me.client.send("cancel")
    await me.client.wait("turn.done", start=start, utterance_id="stopped")
    await asyncio.sleep(1)
    kinds = [m["type"] for m in me.client.messages[start:] if m.get("utterance_id") == "stopped"]
    call.checks.add("2 stop: nothing after the stop", "audio.chunk" not in kinds[kinds.index("audio.stop"):] if "audio.stop" in kinds else call.mock)
    await step("mem_fix_person", "2 a correction replaces the old version, silent", ("silent",), lambda t: has("Alex is your neighbor.") and not has("coworker") and not t["audio"], must=True)
    await step("mem_ask_person", "2 the corrected version is spoken", ("spoken",), lambda t: t["screen"] == ["Alex is your neighbor."], hear="Alex is your neighbor")
    await step("mem_forget_person", "2 forgotten", ("spoken",), lambda t: not has("Alex"), hear="Okay, forgotten", must=True)
    await step("mem_ask_person", "2 and not known any more", ("spoken",), lambda t: t["screen"] == ["I have nothing saved about that."], hear="I have nothing saved about that", must=True)
    if call.mock:  # the mock voice can forget, so its chat goes on
        await step("joke", "2 chat goes on: the mock voice can forget", ("played",))
    else:
        await step("joke", "2 chat stops, because Gemini cannot forget Alex", ("withheld",), lambda t: not t["audio"], refusal_expected=True, must=True)
    await step("lighter", "2 sets go on", ("silent",), lambda t: call.sets() == [(50, 10)] and not t["audio"], must=True)
    await step("mem_off", "2 off: the rest is kept, unused", ("spoken",), lambda t: has("interview") and not me.http("GET", "/v1/memory").json()["settings"]["on"], hear="Memory is off")


async def run_call(me, checks, scenario, *more):
    call = Script(me, checks)
    try:
        await call.open()
        await scenario(call, *more)
        ok = True
    except Stop as reason:
        checks.add(f"STOPPED EARLY: {reason}", False)
        ok = False
    except (asyncio.TimeoutError, StopIteration):
        checks.add("STOPPED EARLY: something expected did not arrive", False)
        ok = False
    finally:
        with contextlib.suppress(Exception):
            await me.client.send("session.end")
            await me.client.wait("session.ended", timeout=5)
        with contextlib.suppress(Exception):
            await me.client.close()
    return call, ok


def report(calls, noticed, folder, prefix):
    sound, listen, turns = b"", [], []
    for number, call in enumerate(calls, 1):
        for turn in call.turns:
            if turn["sound_at_s"] is not None:
                listen.append((len(sound) / 48000 + turn["sound_at_s"], turn["should_say"] or "a short friendly reply"))
        sound += call.sound
        turns += [{"call": number, **t} for t in call.turns]
        print(f"\n--- call {number} ---")
        summary([t for t in call.turns if "opener_ms" in t], call.mock)
    print("\nmemory answers, from the end of speech to the checked answer")
    for turn in turns:
        if turn["line"] in BASELINE and turn["outcome"] == "spoken" and turn["answer_ms"] is not None and turn["timing"]["attempts"]:
            print(f"  call {turn['call']} {turn['line']}: {turn['answer_ms']} ms, tries {turn['timing']['attempts']} (before: {BASELINE[turn['line']]} ms, tries 2)")
    print(f"noticed by itself: {sum(noticed)} of {len(noticed)}")
    print("\nplease listen and compare:")
    for at, what in listen:
        print(f"  {at:5.1f} s  {what}")
    save_sound(folder / f"{prefix}.wav", sound)
    (folder / f"{prefix}-report.json").write_text(json.dumps({"mock": calls[0].mock, "noticed": noticed, "turns": turns}, indent=1), "utf-8")
    if not calls[0].mock:
        print(f"\nlisten to every reply: {folder / f'{prefix}.wav'}\ndetails: {folder / f'{prefix}-report.json'}")


def main_live(confirmed, rehearse, today=None):
    """Two calls, one connection each, with a server restart in between. The second one starts only if the first was clean."""
    checks, calls, noticed = Checks(), [], []
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as temp:
        data = pathlib.Path(temp) if rehearse else ROOT / "data" / "live-demo"  # the prepared phrases are kept between runs
        (data / "companion.db").unlink(missing_ok=True)
        database.migrate(data / "companion.db")
        db = database.connect(data / "companion.db")
        code = auth.new_code(db, fixtures.seed(db))
        db.close()
        server = Server(data, (["--mock-today", today] if today else []) if rehearse else ["--provider", "gemini", "--max-connections", "1", *(["--confirm-free-tier"] if confirmed else [])])
        try:
            server.start()
            me = Person(server, code)
            me.http("PATCH", "/v1/memory/settings", on=True, consent_version=1).raise_for_status()  # the tap on the memory page
            print("\n=== Call 1 ===")
            call, ok = asyncio.run(run_call(me, checks, first_call, noticed))
            calls.append(call)
            if ok:
                print("\n=== Restart; call 2 (the key is asked for again) ===")
                server.stop()
                server.start()
                me.http("PATCH", "/v1/memory/settings", followups=True).raise_for_status()
                call, ok = asyncio.run(run_call(me, checks, second_call))
                calls.append(call)
            else:
                print("\nThe second call is not started. Please do not run this again; send the output.")
            if any(c.turns for c in calls):
                report([c for c in calls if c.turns], noticed, data, "final-live")
        except Exception as error:
            checks.add("run completed", False, f"{type(error).__name__}: {error}")
        finally:
            server.stop()
    failed = sum(not passed for _, passed in checks)
    print(f"\n{len(checks) - failed}/{len(checks)} checks passed." + (" Mock voice: this says nothing about Gemini." if rehearse else ""))
    return 1 if failed else 0


def main(argv=None):
    parser = argparse.ArgumentParser(prog="python -m client.memory_demo")
    parser.add_argument("--live", action="store_true")
    parser.add_argument("--confirm-free-tier", action="store_true")
    parser.add_argument("--rehearse", action="store_true", help="the live scenario with the mock voice; nothing is sent")
    parser.add_argument("--today", help="only with --rehearse: pretend it is this date (YYYY-MM-DD), to look for mistakes that depend on the calendar")
    args = parser.parse_args(argv)
    if args.live or args.rehearse:
        return main_live(args.confirm_free_tier, not args.live, args.today if args.rehearse and not args.live else None)
    checks = Checks()
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as temp:
        data = pathlib.Path(temp)
        database.migrate(data / "companion.db")
        db = database.connect(data / "companion.db")
        codes = [auth.new_code(db, fixtures.seed(db)) for _ in range(2)]
        db.close()
        server = Server(data, ["--mock-today", "2026-12-28"])
        try:
            server.start()
            asyncio.run(run(server, codes, checks))
        except Exception as error:
            checks.add("run completed", False, f"{type(error).__name__}: {error}")
        finally:
            server.stop()
    failed = sum(not passed for _, passed in checks)
    print(f"\n{len(checks) - failed}/{len(checks)} checks passed. Mock voice: this says nothing about Gemini.")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
