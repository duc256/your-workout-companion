"""Gemini Live adapter: fictional text in, native audio out. Never audio in.

Free tier only, fixture text only (enforced by the engine), no automatic retries,
and a local daily connection cap.
"""
import asyncio
import contextlib
import getpass
import json
import os
import re
from datetime import datetime, timedelta, timezone

from .. import memory_call
from .base import Provider, Turn

MODEL = "gemini-live-1"  # never replaced at run time
DAILY_CONNECTION_CAP = 4  # the free limit of 20 a day is shared with the experiments
APPROVED_EXTRA = {}  # {quota day: more connections}, a deliberate exception for one day
INSTRUCTION = """You are an AI companion on a phone call with someone who is lifting weights. You are an AI and say so if asked.
Your main job is to be good company, so the workout is not boring. Talk like a warm friend: listen, react to what they actually said,
tell stories and jokes when they want them, and ask about their day. Do not steer every topic back to lifting.
Match the length and mood to the moment: a few words during a workout exchange, and expressive, natural and as long as it needs to be for
stories, jokes and everyday talk. Vary your reactions; not every set needs praise,
and sometimes one short question about how it felt or what is next is better. Do not ask a question every time.
If they share a problem, listen first and do not lecture. You are not a therapist; if they seem to be in danger, encourage them to reach someone who can help.
You have no live news or internet, so say so instead of inventing news.
You are not a coach: never prescribe weights, reps or plans. You cannot see the user. This call uses invented content.
When the user says they finished a set, call log_completed_set, also when they are unsure or it is the same exercise again.
Call correct_set only when they change something they already told you, like "actually it was sixty five". The app decides whether it is saved and shows it on screen.
Never say that something was saved, never ask whether to save, never read a set back, and do not praise or cheer a set unless they ask for it.
Never guess a weight, unit or rep count. Plans, stories, jokes and other people's lifts are not sets.
Answer questions about past lifts only from get_exercise_history, about records only from get_personal_record, and about rest time only from get_rest_timer.
Every tool result has a "reply" field that says how to answer. When it gives facts, say just those facts, that briefly: the same numbers, units, order and time, no introduction and nothing added.
When a message starts with (app) Say exactly:, reply with only the words after the colon.
In casual talk never state the user's weights, reps or records, and never say anything was saved."""


class Blocked(RuntimeError):
    pass


def api_key(confirmed_free_tier, env=None, prompt=getpass.getpass):
    env = os.environ if env is None else env
    if not confirmed_free_tier:
        raise Blocked("add --confirm-free-tier after checking the AI Studio project is on the Free tier with no billing")
    for name in ("GOOGLE_GEMINI_BASE_URL", "GOOGLE_GENAI_USE_VERTEXAI", "GOOGLE_GENAI_USE_ENTERPRISE"):
        if env.get(name):
            raise Blocked(f"unset {name}; it can redirect requests to another or a paid endpoint")
    key = (env.get("GEMINI_API_KEY") or prompt("Gemini API key (hidden, not saved): ") or "").strip()
    if not key:
        raise Blocked("no API key")
    return key


def build_client(key):
    from google import genai

    # The SDK retries failed HTTP requests unless told otherwise.
    return genai.Client(api_key=key, vertexai=False, http_options={"api_version": "v1beta", "retry_options": {"attempts": 1}})


def why(error):
    """The provider's reason, for this PC's window only. Anything that could be a key is removed."""
    text = f"{type(error).__name__} {getattr(error, 'code', None) or ''} {getattr(error, 'message', None) or error}"
    return " ".join(re.sub(r"AIza[\w-]*|(?i:key=)\S+|[\w-]{30,}", "(removed)", text).split())[:300]


class Ledger:
    def __init__(self, path, cap=DAILY_CONNECTION_CAP, run_cap=None, extra=None):
        self.path, self.cap, self.run_cap, self.extra, self.taken = path, cap, run_cap, extra or {}, 0

    def check(self, now=None):
        """(quota day, counts), or Blocked if today's connections are used up. Uses none."""
        now = now or datetime.now(timezone.utc)
        day = (now - timedelta(hours=8)).date()
        counts = json.loads(self.path.read_text()) if self.path.exists() else {}
        cap = self.cap + self.extra.get(day.isoformat(), 0)
        if counts.get(day.isoformat(), 0) >= cap:
            reset = datetime(day.year, day.month, day.day, 8, tzinfo=timezone.utc) + timedelta(days=1)
            raise Blocked(f"all {cap} live connections this app allows itself per day are used. Try again after {reset.astimezone():%H:%M on %B %d}")
        return day.isoformat(), counts

    def take(self, now=None):
        if self.run_cap is not None and self.taken >= self.run_cap:
            raise Blocked(f"this run may open only {self.run_cap} live connection(s)")
        day, counts = self.check(now)
        counts[day] = counts.get(day, 0) + 1
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(counts))
        self.taken += 1


class GeminiProvider(Provider):
    name = "gemini-live"

    def __init__(self, client, ledger, transcriber, voice, declarations, notes=""):
        self.client, self.ledger, self.transcriber = client, ledger, transcriber
        self.voice, self.declarations, self.notes = voice, declarations, notes
        self._context = self._session = self._reader = None
        self._turn = None
        self._stale = False
        self._spoke = self._generated = self._end_owed = False
        self.handle = None

    def config(self):
        from google.genai import types

        return types.LiveConnectConfig(
            response_modalities=["AUDIO"],
            speech_config=types.SpeechConfig(voice_config=types.VoiceConfig(prebuilt_voice_config=types.PrebuiltVoiceConfig(voice_name=self.voice))),
            system_instruction="\n".join([INSTRUCTION, *([memory_call.INSTRUCTION] if self.allow_memory else []), self.notes]),
            tools=[types.Tool(function_declarations=[*self.declarations, *([memory_call.DECLARATION] if self.allow_memory else [])])],
            thinking_config=types.ThinkingConfig(thinking_level="minimal"),
            output_audio_transcription=types.AudioTranscriptionConfig(),
            context_window_compression=types.ContextWindowCompressionConfig(sliding_window=types.SlidingWindow()),
            session_resumption=types.SessionResumptionConfig(handle=self.handle),
        )

    async def open(self):
        self.ledger.take()
        self._context = self.client.aio.live.connect(model=MODEL, config=self.config())
        try:
            self._session = await asyncio.wait_for(self._context.__aenter__(), 20)
        except Exception as error:
            print(f"the live connection did not open: {why(error)}", flush=True)
            raise
        self._stale, self._turn, self._end_owed = False, None, False
        self._reader = asyncio.create_task(self._read())

    async def close(self):
        if self._reader:
            self._reader.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self._reader
            self._reader = None
        if self._context:
            context, self._context, self._session = self._context, None, None
            with contextlib.suppress(Exception):
                await asyncio.wait_for(context.__aexit__(None, None, None), 10)

    async def start(self, text):
        from google.genai import types

        if self._session is None:  # lost or never opened; a new one is opened for a new message only
            await self.close()
            await self.open()
        if self._turn is not None:  # the new message interrupts an unfinished reply
            if self._generated:
                self._end_owed = True  # nothing but its end mark can still come
            else:
                self._stale = True
        turn = self._turn = Turn()
        self._spoke = self._generated = False
        try:
            await self._session.send_client_content(turns=types.Content(role="user", parts=[types.Part(text=text)]), turn_complete=True)
        except Exception as error:
            await self.close()
            turn.put("error", error)
        return turn

    async def respond(self, turn, responses):
        from google.genai import types

        await self._session.send_tool_response(function_responses=[types.FunctionResponse(id=i, name=n, response=r) for i, n, r in responses])

    async def cancel(self, turn):
        if turn is self._turn:
            self._stale, self._turn = True, None  # anything still arriving is dropped

    async def _read(self):
        try:
            while True:
                async for message in self._session.receive():
                    self._route(message)
        except asyncio.CancelledError:
            raise
        except Exception as error:
            print(f"the live connection ended: {why(error)}", flush=True)
            if self._turn:
                self._turn.put("error", error)
            self._session = None  # the next user action opens a new connection; nothing is resent

    def _route(self, message):
        update = message.session_resumption_update
        if update and update.resumable and update.new_handle:
            self.handle = update.new_handle
        turn = None if self._stale else self._turn
        if message.tool_call and turn:
            self._spoke = False
            turn.put("tool", [(c.id, c.name, c.args) for c in message.tool_call.function_calls])
        content = message.server_content
        if not content:
            return
        if turn and (content.output_transcription or content.model_turn):
            self._spoke, self._end_owed = True, False
        if turn and content.output_transcription and content.output_transcription.text:
            turn.put("transcript", content.output_transcription.text)
        if turn and content.model_turn:
            for part in content.model_turn.parts or []:
                if part.inline_data and part.inline_data.data:
                    turn.put("audio", part.inline_data.data)
        if content.generation_complete and turn and self._spoke:
            # The SDK documents that turn_complete is held back until the audio would have finished playing.
            self._generated = True
            turn.put("generated")
        if content.turn_complete:
            if self._stale:
                self._stale = False  # end of the abandoned reply
            elif self._end_owed:
                self._end_owed = False  # end of a reply already handed over
            elif turn:
                self._turn = None
                turn.put("done")

    def transcribe(self, pcm):
        return self.transcriber(pcm)


class LocalRecognizer:
    """faster-whisper on the CPU. No hint about the expected words is given to it."""

    def __init__(self, directory):
        os.environ.setdefault("HF_HUB_DISABLE_TELEMETRY", "1")
        from faster_whisper import WhisperModel

        self.model = WhisperModel("base.en", device="cpu", compute_type="int8", download_root=str(directory))

    def __call__(self, pcm, rate=24000):
        import numpy

        samples = numpy.frombuffer(pcm[:len(pcm) // 2 * 2], dtype=numpy.int16).astype(numpy.float32) / 32768
        length = int(len(samples) * 16000 / rate)
        samples = numpy.interp(numpy.linspace(0, len(samples), length, endpoint=False), numpy.arange(len(samples)), samples).astype(numpy.float32)
        segments, _ = self.model.transcribe(samples, language="en", beam_size=5, condition_on_previous_text=False)
        return " ".join(segment.text.strip() for segment in segments)
