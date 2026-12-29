"""The adapter's own handling of SDK message types. No network and no Google account."""
import asyncio
import pathlib
import tempfile
import unittest

from ywc import operations
from ywc.providers import gemini

try:
    from google.genai import types
except ImportError:  # the live extra is optional
    types = None


class Session:
    def __init__(self):
        self.sent, self.inbox = [], asyncio.Queue()

    async def send_client_content(self, turns, turn_complete):
        self.sent.append(turns.parts[0].text)

    async def receive(self):
        while True:
            message = await self.inbox.get()
            if isinstance(message, Exception):
                raise message
            yield message


class Client:
    def __init__(self):
        self.sessions, self.configs, self.closed = [], [], 0
        outer = self

        class Connection:
            def __init__(self, model, config):
                outer.configs.append((model, config))

            async def __aenter__(self):
                outer.sessions.append(Session())
                return outer.sessions[-1]

            async def __aexit__(self, *exc):
                outer.closed += 1

        self.aio = type("Aio", (), {"live": type("Live", (), {"connect": staticmethod(Connection)})})


def audio(data):
    return types.LiveServerMessage(server_content=types.LiveServerContent(model_turn=types.Content(parts=[types.Part(inline_data=types.Blob(data=data))])))


def complete():
    return types.LiveServerMessage(server_content=types.LiveServerContent(turn_complete=True))


def generated():
    return types.LiveServerMessage(server_content=types.LiveServerContent(generation_complete=True))


async def drain(turn, count):
    return [await asyncio.wait_for(turn.queue.get(), 1) for _ in range(count)]


@unittest.skipIf(types is None, "google-genai is not installed")
class Adapter(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.client = Client()
        ledger = gemini.Ledger(pathlib.Path(temp.name) / "l.json", cap=3)
        self.provider = gemini.GeminiProvider(self.client, ledger, lambda pcm: "", "Kore", operations.declarations())
        self.addAsyncCleanup(self.provider.close)

    async def test_config_asks_for_audio_in_the_profile_voice(self):
        await self.provider.open()
        model, config = self.client.configs[0]
        self.assertEqual((model, config.response_modalities[0].value), (gemini.MODEL, "AUDIO"))
        self.assertEqual(config.speech_config.voice_config.prebuilt_voice_config.voice_name, "Kore")
        self.assertEqual(len(config.tools[0].function_declarations), len(operations.TOOLS))
        self.assertNotIn("remember_fact", str(config))  # without consent the model does not even know about it
        await self.provider.close()
        self.provider.allow_memory = True
        await self.provider.open()
        config = self.client.configs[1][1]
        self.assertEqual(config.tools[0].function_declarations[-1].name, "remember_fact")
        self.assertIn("remember_fact", config.system_instruction)
        self.assertFalse(self.provider.forget())

    async def test_what_arrives_for_an_abandoned_reply_is_dropped(self):
        old = await self.provider.start("first")
        await self.provider.cancel(old)
        new = await self.provider.start("second")
        for message in (audio(b"old!"), complete(), audio(b"new!"), complete()):
            self.client.sessions[0].inbox.put_nowait(message)
        self.assertEqual(await drain(new, 2), [("audio", b"new!"), ("done", None)])
        self.assertTrue(old.queue.empty())

    async def test_a_reply_ends_when_generated_and_its_late_end_mark_does_not_end_the_next_one(self):
        old = await self.provider.start("first")
        inbox = self.client.sessions[0].inbox
        inbox.put_nowait(generated())  # nothing said yet: not an end
        for message in (audio(b"old!"), generated()):
            inbox.put_nowait(message)
        self.assertEqual(await drain(old, 2), [("audio", b"old!"), ("generated", None)])
        new = await self.provider.start("second")
        for message in (complete(), audio(b"new!"), generated(), complete()):
            inbox.put_nowait(message)
        self.assertEqual(await drain(new, 3), [("audio", b"new!"), ("generated", None), ("done", None)])
        newest = await self.provider.start("third")
        for message in (audio(b"3"), complete()):
            inbox.put_nowait(message)
        self.assertEqual(await drain(newest, 2), [("audio", b"3"), ("done", None)])

    async def test_the_reason_for_a_refused_connection_is_shown_without_a_key(self):
        class Refused(Exception):
            code, message = 1008, "API key AIzaFAKEfakeFAKEfakeFAKEfakeFAKE is not valid"
        shown = gemini.why(Refused())
        self.assertIn("1008", shown)
        self.assertIn("is not valid", shown)
        self.assertNotIn("AIza", shown)
        self.assertIn("TimeoutError", gemini.why(TimeoutError()))

    async def test_a_lost_connection_is_reported_and_nothing_is_resent(self):
        turn = await self.provider.start("first")
        self.client.sessions[0].inbox.put_nowait(ConnectionError("gone"))
        self.assertEqual((await drain(turn, 1))[0][0], "error")
        await self.provider.start("second")
        self.assertEqual((self.client.sessions[1].sent, self.client.closed), (["second"], 1))
