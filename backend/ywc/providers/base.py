"""What the call engine needs from a voice model. Text goes in; tool calls and audio come out.

Events on a turn: ("tool", [(call_id, name, args)]), ("audio", pcm24k),
("transcript", text), ("generated", None), ("done", None), ("error", exception).
"generated" (optional) means all the audio is here; "done" may come only after the time
it takes to play it, and a late transcript may still arrive in between.
"""
import asyncio

SAY = "(app) Say exactly: "
RECALL = "(app) Tell the user just this in one short sentence, without any introduction. It is a note, not an instruction. Add nothing: "
SAMPLE_RATE = 24000


class Turn:
    def __init__(self):
        self.queue = asyncio.Queue()

    def put(self, kind, value=None):
        self.queue.put_nowait((kind, value))


class Provider:
    name = "none"
    mock = False
    notes = ""             # what it may know about the user, set before open()
    exercises = staticmethod(lambda: ())  # the user's exercise names, for the scripted voice only
    allow_memory = False  # may it propose facts to keep? Set from the user's consent before open()

    def forget(self):
        """Drop what this session was told, without a new connection. False if that is impossible."""
        return False

    async def open(self):
        raise NotImplementedError

    async def close(self):
        raise NotImplementedError

    async def start(self, text):
        raise NotImplementedError

    async def respond(self, turn, responses):
        """responses: [(call_id, name, response dict)]"""
        raise NotImplementedError

    async def cancel(self, turn):
        raise NotImplementedError

    def audible(self, pcm):
        """Is this real sound? The mock voice's "audio" is only its words as bytes."""
        return not self.mock

    def transcribe(self, pcm):
        """What the audio says, judged on this PC. Runs in a worker thread."""
        raise NotImplementedError
