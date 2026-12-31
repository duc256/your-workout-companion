"""Record one fictional call from the real backend (mock voice) as Swift test fixtures.

Run with the backend's Python from the repository root:
    backend\\.venv\\Scripts\\python ios\\tools\\record_fixtures.py
"""
import asyncio
import base64
import json
import pathlib
import re
import sys
import tempfile
import time

import httpx

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))

from client.desktop import DesktopClient, enroll  # noqa: E402
from tests.support import LINES, LiveServer  # noqa: E402
from ywc import auth, fixtures  # noqa: E402
from ywc import db as database  # noqa: E402

OUT = ROOT / "ios" / "WorkoutCompanion" / "Tests" / "call.json"
SCRIPT = ("casual", "set_60", "save_that", "actually_65", "heavier", "no_unit", "pounds", "last_time", "timer", "quiet", "chatter", "talk",
          "mem_event", "mem_save_private", "mem_ask_event", "mem_pause", "mem_forget_all", "mem_not_that", "mem_off")


class Recording(DesktopClient):
    log = []

    async def send(self, kind, **body):
        self.log.append({"dir": "out", "msg": {"type": kind, **body}})
        await super().send(kind, **body)


def sanitize(entries):
    names = {}

    def stable(prefix, value):
        return names.setdefault(value, f"{prefix}-{sum(v.startswith(prefix) for v in names.values()) + 1}")

    def clean(value, key=""):
        if isinstance(value, dict):
            return {k: clean(v, k) for k, v in value.items() if k != "at"}
        if isinstance(value, list):
            return [clean(v, key) for v in value]
        if key == "session_id":
            return stable("session", value)
        if key == "utterance_id" and not str(value).startswith("timer-"):
            return stable("utterance", value)
        if key == "confirm_id":
            return "ticket"
        if key in ("text", "edit_text") and isinstance(value, str):
            return re.sub(r"\b(?:Mon|Tues|Wednes|Thurs|Fri|Satur|Sun)day, [A-Z][a-z]+ \d+|On [A-Z][a-z]+ \d+", lambda m: "On December 28" if m.group(0).startswith("On") else "Wednesday, December 30", value)
        if key in ("performed_at", "created_at", "updated_at"):
            return "2026-12-27T18:00:00.000000+00:00"
        if key == "pcm_base64":
            return base64.b64encode(base64.b64decode(value).rstrip(b"\0")[:80]).decode()
        if key.endswith("_ms") and value is not None and key != "endpoint_wait_ms":
            return 10
        return value
    return [clean(e) for e in entries]


async def run(url, token, log):
    client = Recording(url, token, on_message=lambda m: log.append({"dir": "in", "msg": m}))
    client.log = log
    httpx.patch(f"{url}/v1/memory/settings", json={"on": True, "consent_version": 1}, headers={"Authorization": f"Bearer {token}"}).raise_for_status()
    await client.connect()
    for label in SCRIPT:
        await client.say(LINES[label]["text"])
    for text in ("I finished incline press 55 pounds", "10"):  # a set in two pieces: a question, then a recognized set
        await client.say(text)
    await client.wait("timer.ended", timeout=20)
    await asyncio.sleep(0.5)
    await client.send("mute.set", on=True)
    await client.send("mute.set", on=False)
    await client.send("cancel")
    await client.send("session.end")
    await client.wait("session.ended")
    await client.close()


def main():
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as temp:
        path = pathlib.Path(temp) / "f.db"
        database.migrate(path)
        db = database.connect(path)
        profile = fixtures.seed(db)
        log = []
        with LiveServer(path) as server:
            token = enroll(server.url, auth.new_code(db, profile))["token"]
            asyncio.run(run(server.url, token, log))
        db.close()
    OUT.write_text(json.dumps(sanitize(log), indent=1) + "\n", "utf-8", newline="\n")
    print(f"{len(log)} messages -> {OUT.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
