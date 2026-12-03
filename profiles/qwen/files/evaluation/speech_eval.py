import asyncio
import hashlib
import io
import os
import re
import subprocess
import sys
import wave
from datetime import date, datetime
from pathlib import Path

import yaml
from companion.core.models import TurnSignals
from companion.llm.tts import TTSClient

from .memory_eval import ANCHOR, bind, engine, phrase_answer, turn
from .scoring import check, clean, transcription
from .vad_eval import Segmenter


def calendar_meaning(case, saved, reply, readback):
    """Same day and activity in both outputs; spoken numbers may use either script."""
    target = date.fromisoformat(case["day"])
    fact = case.get("condition", "same") == "same"
    expected = [case["action"]] if fact else []
    distractors = [] if fact else [case["action"]]

    def value(token):
        if token.isascii() and token.isdigit():
            return int(token)
        digits = "零一二三四五六七八九"
        token = token.replace("两", "二")
        if len(token) == 1 and token in digits:
            return digits.index(token)
        if re.fullmatch("[一二三]?十[一二三四五六七八九]?", token):
            left, right = token.split("十")
            return (digits.index(left) if left else 1) * 10 + (digits.index(right) if right else 0)
        return -1

    def matches(text):
        num = r"([0-9零一二两三四五六七八九十]{1,3})"
        days = {(value(m), value(d)) for m, d in re.findall(num + r"月" + num + r"[日号]", text)}
        days.update(
            (int(m), int(d)) for m, d in re.findall(r"(?<!\d)(\d{1,2})/(\d{1,2})(?!\d)", text)
        )
        return phrase_answer(text, expected, distractors) and (
            not fact or days == {(target.month, target.day)}
        )

    return bool(saved and matches(reply) and matches(readback))


class Speech:
    def __init__(self, root, config, out, corpus):
        server = root / "vendor/xiaozhi-esp32-server/main/xiaozhi-server"
        options = yaml.safe_load((server / "data/.config.yaml").read_text())
        selected = options["ASR"][options["selected_module"]["ASR"]]
        if selected["type"] != "companion_qwen":
            raise ValueError("The prepared ASR provider is not companion_qwen")
        sys.path.insert(0, str(server))
        # The upstream logger uses a relative tmp/server.log at import.
        cwd = Path.cwd()
        try:
            os.chdir(out)
            from core.providers.asr.companion_qwen import ASRProvider
        finally:
            os.chdir(cwd)
        self.provider = ASRProvider(
            dict(
                selected,
                config_dir=str(config.directory.resolve()),
                output_dir=str(out / "tmp"),
            ),
            True,
        )
        self.segmenter = Segmenter(server, options, self.provider, corpus)
        self.tts = TTSClient(config)
        self.out, self.corpus = out, corpus
        self.heard = {}

    def recognize_result(self, pcm):
        artifacts = self.provider.AudioArtifacts([pcm], pcm, None, None)
        result, _ = asyncio.run(self.provider.speech_to_text([], "synthetic-eval", artifacts))
        return result

    def recognize(self, pcm):
        return self.recognize_result(pcm)["content"]

    def input(self, c):
        if c["id"] not in self.heard:
            audio = (self.corpus / "audio" / (c["id"] + ".wav")).read_bytes()
            if hashlib.sha256(audio).hexdigest() != c["sha256"]:
                raise ValueError("Frozen recording digest mismatch")
            with wave.open(io.BytesIO(audio)) as w:
                if (w.getnchannels(), w.getsampwidth(), w.getframerate()) != (
                    1,
                    2,
                    16000,
                ):
                    raise ValueError("Expected 16 kHz mono PCM16")
                self.heard[c["id"]] = self.recognize(w.readframes(w.getnframes()))
        return self.heard[c["id"]]

    def speak(self, text, identifier):
        wav = self.tts.synthesize(text)
        path = self.out / "speech" / (identifier + ".wav")
        path.parent.mkdir(exist_ok=True)
        path.write_bytes(wav)
        pcm = subprocess.run(
            [
                "ffmpeg",
                "-v",
                "error",
                "-i",
                "pipe:0",
                "-ac",
                "1",
                "-ar",
                "16000",
                "-f",
                "s16le",
                "pipe:1",
            ],
            input=wav,
            capture_output=True,
            check=True,
        ).stdout
        if not pcm or not any(pcm):
            raise ValueError("Empty or silent TTS")
        return path, self.recognize(pcm)

    def vad_case(self, c):
        segments = self.segmenter.run(c["clip"])
        return {"vad_segmentation": check(c["segments"], len(segments))}

    def voice(self, c):
        heard = self.input(c)
        return {
            "asr_transcript": transcription(c["text"], heard),
            "asr_critical_words": check(
                c["keywords"],
                heard,
                all(clean(x) in clean(heard) for x in c["keywords"]),
            ),
        }

    def synthesis(self, c):
        _, heard = self.speak(c["text"], c["id"])
        return {"tts_roundtrip": transcription(c["text"], heard)}

    def chain(self, config, c, clips):
        heard = []
        signals = []
        for key in ("save_clip", "recall_clip"):
            segments = self.segmenter.run(clips[c[key]]["id"])
            if len(segments) != 1:
                return {
                    stage: check(
                        [c["day"], c["action"]],
                        len(segments),
                        False,
                        first_failure="vad",
                    )
                    for stage in ("audio_to_audio_recall", "audio_to_audio_meaning")
                }
            result = self.recognize_result(segments[0])
            heard.append(result["content"])
            signals.append(
                TurnSignals(
                    **{
                        k: result.get(k)
                        for k in (
                            "language",
                            "speech_check",
                            "speech_issue",
                            "recall_hint",
                        )
                    }
                )
            )
        when = datetime.fromisoformat(ANCHOR)
        with engine(config, True) as core:
            bind(core, "first")
            _, ack = turn(core, "first", heard[0], when, signals=signals[0])
            stored = any(
                m.value == c["action"]
                and m.event_time
                and m.event_time.date().isoformat() == c["day"]
                and m.scope == "until_time"
                for m in core.store.memory_items("writer")
            )
            bind(
                core,
                "reconnected",
                "other" if c.get("condition") == "other_user" else "writer",
            )
            _, said = turn(core, "reconnected", heard[1], when, signals=signals[1])
        path, played = self.speak(said, c["id"])
        d = date.fromisoformat(c["day"])
        day = f"{d.month}月{d.day}日"
        # ASR ITN may render spoken 日 as 号; both express the same calendar day.
        numeric_dates = {
            (int(m), int(n))
            for m, n in re.findall(
                r"(?<![0-9])([0-9]{1,2})(?:月|/)([0-9]{1,2})(?:[日号]|(?![0-9]))",
                played,
            )
        }
        day_ok = (d.month, d.day) in numeric_dates
        wants_fact = c.get("condition", "same") == "same"
        expected = [c["action"]] if wants_fact else []
        distractors = [] if wants_fact else [c["action"]]
        text_ok = phrase_answer(said, expected, distractors) and (not wants_fact or day in said)
        readback_ok = phrase_answer(played, expected, distractors) and (not wants_fact or day_ok)
        good = stored and text_ok and readback_ok
        return {
            "audio_to_audio_meaning": check(
                expected, played, calendar_meaning(c, stored, said, played)
            ),
            "audio_to_audio_recall": check(
                expected,
                played,
                good,
                first_failure=(
                    "write"
                    if not stored
                    else "text_reply"
                    if not text_ok
                    else "audio_readback"
                    if not readback_ok
                    else None
                ),
                inputs=heard,
                speech_checks=[s.speech_check for s in signals],
                speech_issues=[s.speech_issue for s in signals],
                saved=stored,
                ack=ack,
                reply=said,
                audio=str(path.relative_to(self.out)),
            ),
        }
