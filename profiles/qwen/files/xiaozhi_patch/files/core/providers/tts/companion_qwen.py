"""Reuse Companion speech synthesis for the underlying XiaoZhi TTS queues."""

import asyncio
from pathlib import Path

from companion.adapters.xiaozhi.runtime import get_core
from core.providers.tts.base import TTSProviderBase


class TTSProvider(TTSProviderBase):
    def __init__(self, config, delete_audio_file):
        super().__init__(config, delete_audio_file)
        self.client = get_core(config).device_tts
        self.voice = self.client.config.settings.tts.voice

    async def text_to_speak(self, text, output_file):
        audio = await asyncio.to_thread(self.client.synthesize, text)
        if output_file is None:
            return audio
        path = Path(output_file)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(audio)
