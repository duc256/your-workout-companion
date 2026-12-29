"""A scripted stand-in for the voice model. Its "audio" is the words as bytes.

It is not speech and says nothing about Gemini.
"""
from .base import RECALL, SAMPLE_RATE, SAY, Provider, Turn


def mock_audio(words):
    data = words.encode()
    return data + bytes(max(SAMPLE_RATE // 5 * 2 - len(data), 0) + len(data) % 2)


def mock_words(pcm):
    return pcm.rstrip(b"\0").decode(errors="ignore")


class MockProvider(Provider):
    name, mock = "mock", True

    def __init__(self, script, faults=None):
        """script: {text: {"tool", "args", "then"?} | {"reply"}}. "then" is what it says after the result, asked for or not;
        without it, it says the facts it was given. faults is for tests."""
        self.script, self.faults = script, faults if faults is not None else {}
        self.sent, self.calls, self.responses = [], 0, []
        self.pending = {}

    async def open(self):
        if self.faults.get("open"):
            raise ConnectionError("mock provider unavailable")

    async def close(self):
        pass

    async def start(self, text):
        self.sent.append(text)
        turn = Turn()
        fault = self.faults.pop(text, None)
        if fault == "disconnect":
            turn.put("error", ConnectionError("mock connection lost"))
        elif fault == "silent":
            turn.put("done")
        elif fault == "hang":
            pass
        elif text.startswith(SAY) and not isinstance(fault, dict):
            self._speak(turn, text[len(SAY):])
        elif text.startswith(RECALL) and not isinstance(fault, dict):
            self._speak(turn, self.faults.get("recall", lambda w: w)(text[len(RECALL):]))
        else:
            spec = fault if isinstance(fault, dict) else self.script.get(text.split("\n(app)")[0], {"reply": "I hear you."})
            if "tool" in spec:
                self.calls += 1
                self.pending = spec
                calls = [spec, *spec.get("also", [])]
                turn.put("tool", [(f"mock-{self.calls}-{i}", c["tool"], c.get("args", {})) for i, c in enumerate(calls)])
            else:
                turn.put("transcript", spec["reply"])
                turn.put("audio", mock_audio(spec["reply"]))
                turn.put("done")
        return turn

    def _speak(self, turn, words):
        words = self.faults.get("alter", lambda w: w)(words)
        if words:
            turn.put("transcript", words)
            turn.put("audio", mock_audio(words))
        turn.put("done")

    async def respond(self, turn, responses):
        self.responses = responses
        facts = " ".join(r["facts"] for *_, r in responses if r.get("facts"))
        self._speak(turn, self.pending.get("then", facts))

    async def cancel(self, turn):
        pass

    def forget(self):
        return True  # it keeps no context

    def transcribe(self, pcm):
        return mock_words(pcm)
