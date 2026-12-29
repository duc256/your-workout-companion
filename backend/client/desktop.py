"""Development client for the same API and WebSocket the iPhone app will use.

It sends finalized text where the phone would send on-device recognition results.
It never opens a microphone. Typed use:  python -m client.desktop --code XXXXXXXXXX
"""
import argparse
import asyncio
import base64
import json
import ssl
import sys
import time
import uuid

import httpx
from websockets.asyncio.client import connect


def enroll(base, code, cafile=None, name="desktop client"):
    verify = ssl.create_default_context(cafile=cafile) if cafile else True
    reply = httpx.post(f"{base}/v1/enroll", json={"code": code, "device_name": name}, verify=verify, timeout=10)
    reply.raise_for_status()
    return reply.json()


class DesktopClient:
    def __init__(self, base, token, cafile=None, on_message=None):
        self.base, self.token, self.cafile = base, token, cafile
        self.on_message = on_message or (lambda message: None)
        self.socket = self.ready = self.session_id = None
        self.messages = []
        self._arrived = asyncio.Condition()
        self._reader = None
        self.timers = {}
        self.features = ["memory"]

    async def connect(self):
        url = self.base.replace("http", "ws", 1) + "/v1/calls"
        secure = ssl.create_default_context(cafile=self.cafile) if url.startswith("wss") else None
        self.socket = await connect(url, additional_headers={"Authorization": f"Bearer {self.token}"}, ssl=secure, max_size=2**20)
        self._reader = asyncio.create_task(self._read())
        start = len(self.messages)
        await self.send("hello", protocol=1, features=self.features, **({"session_id": self.session_id} if self.session_id else {}))
        self.ready = await self.wait("ready", start=start, timeout=180)  # a live provider prepares its phrases first
        self.session_id = self.ready["session_id"]
        for timer in self.ready["running_timers"]:
            self._arm(timer["timer_id"], timer.get("remaining_ms", timer["seconds"] * 1000) / 1000, restart=False)
        return self.ready

    async def _read(self):
        try:
            async for raw in self.socket:
                message = json.loads(raw)
                message["at"] = time.monotonic()
                if message["type"] == "timer.started":
                    self._arm(message["timer_id"], message["seconds"])
                elif message["type"] == "timer.ended" and message["timer_id"] in self.timers:
                    task = self.timers.pop(message["timer_id"])
                    if task is not asyncio.current_task():
                        task.cancel()
                self.messages.append(message)
                self.on_message(message)
                async with self._arrived:
                    self._arrived.notify_all()
        except Exception:
            pass

    def _arm(self, timer_id, seconds, restart=True):
        """The phone owns the countdown: monotonic, and independent of the network and the AI."""
        if timer_id in self.timers:
            if not restart:
                return
            self.timers[timer_id].cancel()

        async def expire():
            await asyncio.sleep(seconds)
            while True:  # report it once a connection is there
                try:
                    await self.send("timer.expired", timer_id=timer_id)
                    return
                except Exception:
                    await asyncio.sleep(0.2)
        self.timers[timer_id] = asyncio.create_task(expire())

    async def send(self, kind, **body):
        await self.socket.send(json.dumps({"type": kind, **body}))

    async def wait(self, kind, start=0, timeout=40, **match):
        def found():
            return next((m for m in self.messages[start:] if m["type"] == kind and all(m.get(k) == v for k, v in match.items())), None)
        async with self._arrived:
            await asyncio.wait_for(self._arrived.wait_for(found), timeout)
        return found()

    async def say(self, text, utterance_id=None, wait_ms=700):
        """One utterance, start to finish. Returns what happened."""
        uid = utterance_id or uuid.uuid4().hex
        start = len(self.messages)
        await self.send("speech.start", utterance_id=uid)
        await self.send("speech.partial", utterance_id=uid, text=text.split()[0])
        sent = time.monotonic()
        await self.send("utterance.final", utterance_id=uid, text=text, endpoint_wait_ms=wait_ms)
        done = await self.wait("turn.done", start=start, utterance_id=uid)
        return self.turn(uid, start, sent, wait_ms, done)

    def turn(self, uid, start, sent, wait_ms, done):
        mine = [m for m in self.messages[start:] if m.get("utterance_id") == uid]
        audio = [m for m in mine if m["type"] == "audio.chunk"]

        def since_speech_end(kind):
            first = next((m for m in audio if m["kind"] == kind), None)
            return None if first is None else round((first["at"] - sent) * 1000 + wait_ms)
        return {"id": uid, "outcome": done["outcome"], "reason": done["reason"], "timing": done["timing"],
                "replayed": any(m.get("replayed", False) for m in mine if m["type"] == "record.updated"),
                "memory": [(m["action"], i["text"], i["sensitive"]) for m in mine if m["type"] == "memory.updated" for i in m["items"]],
                "screen": [m["text"] for m in mine if m["type"] == "screen"],
                "status": [m["status"] for m in mine if m["type"] == "screen"],
                "sets": [s for m in mine if m["type"] == "record.updated" for s in m["sets"]],
                "audio": b"".join(base64.b64decode(m["pcm_base64"]) for m in audio if m["kind"] != "opener"),
                "opener_ms": since_speech_end("opener"), "answer_ms": since_speech_end("factual"), "casual_ms": since_speech_end("casual")}

    async def close(self):
        for task in self.timers.values():
            task.cancel()
        self.timers.clear()
        await self.drop()

    async def drop(self):
        """Lose the connection but keep local state, as a phone would."""
        if self._reader:
            self._reader.cancel()
        if self.socket:
            await self.socket.close()


def printer(message):
    kind = message["type"]
    if kind == "audio.chunk":
        if message["chunk"] == 1 or message["final"]:
            label = "MOCK audio" if message["mock"] else "audio"
            print(f"  [{label}: {message['kind']}{' end' if message['final'] else ''}]")
    elif kind == "screen":
        print(f"  screen ({message['status']}): {message['text']}")
    elif kind == "record.updated":
        for item in message["sets"]:
            print(f"  record: set {item['set_id']} rev {item['revision']}: {item['exercise']} {item['weight']} {item['unit']} x {item['reps']}")
    elif kind in ("error", "timer.started", "timer.ended", "state", "session.ended", "audio.stop", "turn.done", "memory.updated", "memory.removed", "memory.state", "memory.confirm"):
        print("  " + kind + " " + json.dumps({k: v for k, v in message.items() if k not in ("type", "seq", "at", "timing", "thinking")}))


async def typed(base, token, cafile):
    client = DesktopClient(base, token, cafile, printer)
    ready = await client.connect()
    print(f"connected ({'MOCK voice' if ready['mock'] else 'live'}). Type a line, or /quiet /talk /mute /unmute /cancel /end /quit")
    controls = {"/quiet": ("quiet.set", {"on": True}), "/talk": ("quiet.set", {"on": False}), "/mute": ("mute.set", {"on": True}),
                "/unmute": ("mute.set", {"on": False}), "/cancel": ("cancel", {}), "/end": ("session.end", {})}
    try:
        while True:
            line = (await asyncio.to_thread(input, "> ")).strip()
            if line == "/quit":
                break
            if line in controls:
                kind, body = controls[line]
                await client.send(kind, **body)
                await asyncio.sleep(0.2)
                if line == "/end":
                    break
            elif line:
                await client.say(line)
    finally:
        await client.close()


def main(argv=None):
    parser = argparse.ArgumentParser(prog="python -m client.desktop")
    parser.add_argument("--url", default="http://127.0.0.1:8765")
    parser.add_argument("--code", required=True, help="from: python -m ywc pair")
    parser.add_argument("--cacert")
    args = parser.parse_args(argv)
    try:
        token = enroll(args.url, args.code, args.cacert)["token"]  # kept in memory only
        asyncio.run(typed(args.url, token, args.cacert))
    except (httpx.HTTPError, OSError) as error:
        print(f"could not connect: {error}", file=sys.stderr)
        return 1
    except (KeyboardInterrupt, EOFError):
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
