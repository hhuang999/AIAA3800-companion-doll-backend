"""Feed timed 60 ms Opus packets through the prepared server's VAD and ASR buffer."""

import asyncio
import math
import random
import struct
import wave
from collections import deque
from types import SimpleNamespace
from unittest.mock import patch


def pcm_clip(corpus, clip):
    if clip.startswith("V"):
        with wave.open(str(corpus / "audio" / (clip + ".wav"))) as w:
            return w.readframes(w.getnframes())
    if clip == "silence":
        return bytes(64000)
    if clip == "tone":
        signal = [int(3200 * math.sin(2 * math.pi * n * 440 / 16000)) for n in range(32000)]
    elif clip == "white_noise":
        rng = random.Random(1201)
        signal = [rng.randint(-2300, 2300) for _ in range(32000)]
    else:
        raise ValueError("Unknown VAD fixture")
    return struct.pack("<32000h", *signal)


def opus_frames(pcm):
    import opuslib_next

    encoder = opuslib_next.Encoder(16000, 1, opuslib_next.APPLICATION_VOIP)
    decoder = opuslib_next.Decoder(16000, 1)
    for offset in range(0, len(pcm), 1920):
        frame = pcm[offset : offset + 1920].ljust(1920, b"\0")
        yield decoder.decode(encoder.encode(frame, 960), 960)


class Segmenter:
    def __init__(self, server, options, provider, corpus):
        import yaml
        from core.providers.vad.silero import VADProvider

        base = yaml.safe_load((server / "config.yaml").read_text())
        name = options["selected_module"].get("VAD", base["selected_module"]["VAD"])
        settings = {**base["VAD"].get(name, {}), **options.get("VAD", {}).get(name, {})}
        folder = (server / settings["model_dir"]).resolve()
        self.vad = VADProvider(dict(settings, model_dir=str(folder)))
        self.provider, self.corpus = provider, corpus
        self.model_file = folder / "src/silero_vad/data/silero_vad.onnx"

    def run(self, clip):
        from core.providers.vad import silero

        conn = SimpleNamespace(
            asr=self.provider,
            client_listen_mode="auto",
            client_have_voice=False,
            client_voice_stop=False,
            last_is_voice=False,
            vad_last_voice_time=0,
            client_voice_window=deque(maxlen=5),
            client_audio_buffer=bytearray(),
            asr_audio=[],
        )

        def reset():
            conn.client_have_voice = conn.client_voice_stop = conn.last_is_voice = False
            conn.client_voice_window.clear()
            conn.client_audio_buffer.clear()
            conn.asr_audio.clear()
            conn.vad_last_voice_time = 0

        conn.reset_audio_states = reset
        output = []

        async def capture(connection, frames):
            output.append(b"".join(frames))

        async def replay():
            stream = bytes(19200) + pcm_clip(self.corpus, clip) + bytes(48000)
            for i, pcm in enumerate(opus_frames(stream)):
                clock.time = lambda i=i: 1 + i * 0.060
                detected = self.vad.is_vad(conn, pcm)
                await self.provider.receive_audio(conn, pcm, detected)

        clock = SimpleNamespace()
        try:
            # Replace only the VAD module's wall clock, never the global clock.
            with (
                patch.object(silero, "time", clock),
                patch.object(self.provider, "handle_voice_stop", capture),
            ):
                asyncio.run(replay())
        finally:
            self.vad.release_conn_resources(conn)
        return output
