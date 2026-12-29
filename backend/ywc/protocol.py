"""WebSocket protocol version 1. JSON text frames only; there is no inbound audio type.

See docs/protocol.md.
"""
from typing import Literal, Optional, Union

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter

VERSION = 1
MAX_FRAME = 4096
_ID = r"^[A-Za-z0-9_.:-]{1,64}$"


class _Message(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Hello(_Message):
    type: Literal["hello"]
    protocol: int
    session_id: Optional[str] = Field(None, pattern=_ID)
    features: list[Literal["memory", "introduction"]] = Field(default_factory=list, max_length=4)  # what this client can show; without it, memory stays out of the call


class SpeechStart(_Message):
    type: Literal["speech.start"]
    utterance_id: str = Field(pattern=_ID)


class SpeechPartial(_Message):
    """Accepted and ignored: partial text never reaches records or the provider."""
    type: Literal["speech.partial"]
    utterance_id: str = Field(pattern=_ID)
    text: str = Field(max_length=500)


class UtteranceFinal(_Message):
    type: Literal["utterance.final"]
    utterance_id: str = Field(pattern=_ID)
    text: str = Field(min_length=1, max_length=500)
    endpoint_wait_ms: int = Field(0, ge=0, le=60000)


class Cancel(_Message):
    type: Literal["cancel"]


class QuietSet(_Message):
    type: Literal["quiet.set"]
    on: bool


class MuteSet(_Message):
    type: Literal["mute.set"]
    on: bool


class TimerExpired(_Message):
    type: Literal["timer.expired"]
    timer_id: int


class TimerCancel(_Message):
    type: Literal["timer.cancel"]
    timer_id: int


class SessionEnd(_Message):
    type: Literal["session.end"]


CLIENT = TypeAdapter(Union[Hello, SpeechStart, SpeechPartial, UtteranceFinal, Cancel, QuietSet, MuteSet, TimerExpired, TimerCancel, SessionEnd])
