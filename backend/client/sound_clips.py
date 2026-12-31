"""Makes the sounds for the offline sound check with a Windows voice, and listens to each one once.

python -m client.sound_clips      nothing is sent anywhere; Windows only; about a minute

Only the made-up sentences listed in ywc/providers/soundcheck.py. A clip the local recognizer does not understand is not used.
"""
import json
import os
import pathlib
import re
import subprocess
import sys
import tempfile
import wave

from ywc import text as rules
from ywc.providers import soundcheck
from ywc.providers.gemini import LocalRecognizer

from . import speech_check

FOLDER = speech_check.ROOT / "data" / "sound-check"
LONG = (soundcheck.COUNT, soundcheck.STORY, soundcheck.ECHO)  # played as chat, so they need not match word for word


def main():
    os.environ["HF_HUB_OFFLINE"] = "1"
    FOLDER.mkdir(parents=True, exist_ok=True)
    wanted, heard = soundcheck.sentences(), {}
    with tempfile.TemporaryDirectory() as temp:
        folder = pathlib.Path(temp)
        jobs = [{"path": str(folder / f"{i}.wav"), "text": text} for i, text in enumerate(wanted)]
        (folder / "jobs.json").write_text(json.dumps(jobs), "utf-8")
        subprocess.run(["powershell", "-NoProfile", "-Command", speech_check.SPEAK.replace("(16000,", "(24000,")], check=True, env={**os.environ, "YWC_JOBS": str(folder / "jobs.json")})
        listen = LocalRecognizer(speech_check.ROOT / "data" / "asr")
        for job, text in zip(jobs, wanted):
            with wave.open(job["path"]) as sound:
                assert (sound.getframerate(), sound.getsampwidth(), sound.getnchannels()) == (24000, 2, 1)
                pcm = sound.readframes(sound.getnframes())
            said = listen(pcm)
            heard_well = rules.matches(re.sub(r"(?i)\b(in|de)clined\b", r"\1cline", said), text)  # the speech gate takes both spellings too
            if text in LONG or heard_well:
                soundcheck.path(FOLDER, text).write_bytes(pcm)
                heard[text] = said
            else:
                print(f"not used, stays silent: {text!r} was heard as {said!r}")
    (FOLDER / "clips.json").write_text(json.dumps(heard, indent=1), "utf-8")
    print(f"{len(heard)} of {len(wanted)} test sounds ready in {FOLDER}")
    return 0 if all(text in heard for text in LONG) else 1


if __name__ == "__main__":
    sys.exit(main())
