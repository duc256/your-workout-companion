import asyncio
import contextlib
import pathlib
import tempfile
import threading
import time
import unittest

import uvicorn

from client.demo import free_port
from client.desktop import DesktopClient, enroll
from ywc import auth, fixtures
from ywc import db as database
from ywc.app import create_app
from ywc.providers.mock import MockProvider

LINES = fixtures.load()["lines"]


class TempDatabase(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(temp.cleanup)
        self.dir = pathlib.Path(temp.name)
        self.path = self.dir / "t.db"
        database.migrate(self.path)
        self.db = database.connect(self.path)
        self.addCleanup(self.db.close)

    def session(self, profile, session_id, started="2026-12-27T10:00:00+00:00"):
        self.db.execute("INSERT INTO sessions (id, profile_id, started_at) VALUES (?,?,?)", (session_id, profile, started))
        return session_id


class LiveServer:
    """The real app on a real socket, with a mock provider the test can break."""

    def __init__(self, path, script=None, live_texts=None, ssl=()):
        self.faults, self.providers = {}, []
        script = script or fixtures.mock_script()

        def factory(voice):
            self.providers.append(MockProvider(script, self.faults))
            return self.providers[-1]
        self.port = free_port()
        extra = dict(zip(("ssl_certfile", "ssl_keyfile"), map(str, ssl)))
        self.server = uvicorn.Server(uvicorn.Config(create_app(path, factory, live_texts), host="127.0.0.1", port=self.port,
                                                    log_level="critical", **extra))
        self.url = f"{'https' if ssl else 'http'}://127.0.0.1:{self.port}"
        self.thread = threading.Thread(target=self.server.run, daemon=True)

    def __enter__(self):
        self.thread.start()
        deadline = time.monotonic() + 20
        while not self.server.started:
            if time.monotonic() > deadline:
                raise RuntimeError("test server did not start")
            time.sleep(0.02)
        return self

    def __exit__(self, *exc):
        self.server.should_exit = True
        self.thread.join(20)


class EndToEnd(unittest.IsolatedAsyncioTestCase):
    live_texts = None

    def setUp(self):
        TempDatabase.setUp(self)
        self.profile = fixtures.seed(self.db)
        self.server = LiveServer(self.path, live_texts=self.live_texts)
        self.server.__enter__()
        self.addCleanup(self.server.__exit__, None, None, None)

    def token(self, profile=None):
        return enroll(self.server.url, auth.new_code(self.db, profile or self.profile))["token"]

    async def client(self, token=None):
        client = DesktopClient(self.server.url, token or self.token())
        await client.connect()
        self.addAsyncCleanup(client.close)
        return client

    async def say(self, client, label, **kwargs):
        return await client.say(LINES[label]["text"], **kwargs)

    def rows(self, session_id):
        return [(r["weight"], r["reps"], r["revision"]) for r in
                self.db.execute("SELECT weight, reps, revision FROM sets WHERE session_id=? ORDER BY id", (session_id,))]
