"""Sentence-level Qwen transcription for the XiaoZhi audio pipeline."""

import asyncio
import base64
import os
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx
from companion.core.config import Config
from companion.memory.speech import disagreement, recall_hint, second_listen
from core.providers.asr.base import ASRProviderBase
from core.providers.asr.dto.dto import InterfaceType


class ASRProvider(ASRProviderBase):
    def __init__(self, config, delete_audio_file):
        super().__init__()
        self.interface_type = InterfaceType.NON_STREAM
        self.output_dir = config.get("output_dir", "tmp/")
        Path(self.output_dir).mkdir(parents=True, exist_ok=True)
        self.delete_audio_file = delete_audio_file
        self.model = config["model_name"]
        settings = Config(Path(config["config_dir"])).settings
        self.settings = settings.llm
        self.timezone = ZoneInfo(settings.runtime.timezone)

    async def speech_to_text(self, opus_data, session_id, artifacts=None):
        if artifacts is None:
            return "", None
        key = os.environ[self.settings.api_key_env]
        audio = base64.b64encode(self._pcm_to_wav(artifacts.pcm_bytes)).decode("ascii")
        async with httpx.AsyncClient(base_url=self.settings.base_url, timeout=15) as client:
            message = await self.transcribe(client, key, audio, itn=True)
            text = (message.get("content") or "").strip()
            check = issue = hint = None
            if second_listen(text):
                # Listen to the same waveform, without showing the first transcript or
                # any user's stored facts to the recognizer. Keep the primary transcript.
                try:
                    other = await asyncio.wait_for(
                        self.transcribe(client, key, audio, itn=False), timeout=3
                    )
                    alternate = (other.get("content") or "").strip()
                except (
                    asyncio.TimeoutError,
                    httpx.HTTPError,
                    KeyError,
                    ValueError,
                    IndexError,
                ):
                    alternate = ""
                issue = disagreement(text, alternate, datetime.now(self.timezone).date())
                if issue == "recall":
                    hint = recall_hint(alternate)
                check = "unavailable" if not alternate else "conflict" if issue else "agree"
        info = next(
            (item for item in message.get("annotations") or [] if item["type"] == "audio_info"),
            {},
        )
        emotion = info.get("emotion")
        return {
            "content": text,
            "speech_check": check,
            "recall_hint": hint,
            "speech_issue": issue,
            "language": info.get("language"),
            "raw_emotion": emotion.upper() if emotion else None,
        }, artifacts.file_path

    async def transcribe(self, client, key, audio, *, itn):
        response = await client.post(
            "/chat/completions",
            headers={"Authorization": f"Bearer {key}"},
            json={
                "model": self.model,
                "messages": [
                    {
                        "role": "user",
                        "content": [
                            {
                                "type": "input_audio",
                                "input_audio": {"data": f"data:audio/wav;base64,{audio}"},
                            }
                        ],
                    }
                ],
                "stream": False,
                "asr_options": {"enable_itn": itn},
            },
        )
        response.raise_for_status()
        return response.json()["choices"][0]["message"]
