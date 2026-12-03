import base64
import io
import json
import struct
import wave
from functools import partial

import httpx
import pytest
from companion.llm.tts import TTSClient


@pytest.mark.parametrize(
    ("text", "hint"), [("你好。", {}), ("I’m listening.", {"language_type": "English"})]
)
@pytest.mark.parametrize("inline", [True, False])
def test_qwen_wav_synthesis(config, monkeypatch, tmp_path, inline, text, hint):
    stream = io.BytesIO()
    with wave.open(stream, "wb") as wav:
        wav.setparams((1, 2, 24000, 0, "NONE", "not compressed"))
        wav.writeframes(b"\0\0" * 2400)
    audio = stream.getvalue()
    streaming_wav = bytearray(audio)
    struct.pack_into("<I", streaming_wav, 4, 0x7FFFFFFF)
    struct.pack_into("<I", streaming_wav, 40, 0x7FFFFF9A)
    monkeypatch.setenv(config.settings.llm.api_key_env, "test-key")
    monkeypatch.delenv("DASHSCOPE_BASE_URL", raising=False)

    def respond(request):
        if request.method == "GET":
            assert not inline
            assert (
                str(request.url)
                == "https://dashscope-result-bj.oss-cn-beijing.aliyuncs.com/audio.wav"
            )
            assert "authorization" not in request.headers
            return httpx.Response(200, content=bytes(streaming_wav))
        assert request.method == "POST"
        assert request.url.path == "/api/v1/services/aigc/multimodal-generation/generation"
        assert request.headers["authorization"] == "Bearer test-key"
        assert json.loads(request.content) == {
            "model": "qwen3-tts-flash",
            "input": {"text": text, "voice": "Ethan", **hint},
        }
        speech = (
            {"data": base64.b64encode(audio).decode()}
            if inline
            else {"url": "http://dashscope-result-bj.oss-cn-beijing.aliyuncs.com/audio.wav"}
        )
        return httpx.Response(200, json={"output": {"audio": speech}})

    factory = partial(httpx.Client, transport=httpx.MockTransport(respond))
    monkeypatch.setattr(httpx, "Client", factory)
    client = TTSClient(config)
    try:
        assert client.synthesize(text) == audio
        cached = tmp_path / f"{client.cache_key(text)}.wav"
        cached.write_bytes(streaming_wav)
        assert client.fixed_audio(text, tmp_path) == (audio, 0.1)
        assert cached.read_bytes() == audio
    finally:
        client.close()
