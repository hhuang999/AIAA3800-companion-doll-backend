# Qwen voice and cross-session memory backend for Xiaozhi

This profile packages the backend used in the bilingual voice and memory evaluation. It uses the standard Xiaozhi WebSocket protocol with 16 kHz mono Opus input. English and Mandarin turns can alternate in one session. Spoken names and dated plans can be saved immediately and recalled after reconnection. The consolidation step checks longer-term claims against their source turns. Selected ambiguous speech gets a second ASR pass with a three-second limit.

## Prepare the runtime

From a full clone of this repository, with the profile branch checked out, run the following with Python 3.10+ and Git.

```sh
python3 profiles/qwen/materialize.py ../kindren-qwen
cd ../kindren-qwen
```

The exporter applies the backend changes to this repository’s public revision `79a008eef99537e92240bf3c85d63c0eb6cab10c`, the course runtime used for these measurements. It reads the base, patch and additional files from Git and writes the result to a new directory. This lets you run the measured version alongside the default Kindren backend. Use separate storage for each runtime.

## Start a Linux server

Docker Compose runs a voice service, authenticated connection discovery and a Caddy HTTPS gateway. Set the DNS name of your server and allow incoming HTTPS traffic. The default Caddy setup also uses port 80 for certificate issuance.

```sh
cp .env.example .env
# Set COMPANION_DOMAIN and DASHSCOPE_API_KEY in .env
docker compose config -q
docker compose build voice
docker compose --profile setup run --rm prepare
docker compose run --rm --no-deps voice python -m companion.tools.provision_device \
  --device-id example-client --user-key example-user --output data/private/example-client.json
docker compose up -d voice ota gateway
```

Use the client’s actual protocol ID when provisioning. The private output file contains its bearer credential. Configure a compatible Xiaozhi client to send the registered `Device-Id` and `Authorization: Bearer <token>` headers. The discovery endpoint is `https://<your-domain>/xiaozhi/ota/` with POST. The voice endpoint is `wss://<your-domain>/xiaozhi/v1/`. Keep the mounted `data/` directory for persistent memory. Preparation synthesizes fixed English and Mandarin prompts and consumes API quota.

| Function | DashScope model |
| --- | --- |
| Speech recognition | qwen3-asr-flash |
| Dialogue, risk and evidence review | qwen-flash |
| Planning and memory extraction | qwen-plus |
| Speech synthesis | qwen3-tts-flash, Ethan |

One server-side DashScope key is used for these models. The default endpoint is the mainland China compatible API. An optional `DASHSCOPE_BASE_URL` can select the compatible-mode endpoint for your key’s region.

## Reproduce the checks

From the exported runtime, use Python 3.10 and install the backend and test dependencies.

```sh
python3.10 -m venv .venv
. .venv/bin/activate
python -m pip install -e './companion[test]'
python -m pytest -q companion/tests
python -m evaluation.run --split eval --groups text
```

The full speech and model evaluation uses the pinned Xiaozhi server checkout, its speech dependencies, FFmpeg and DashScope credentials. The exported runtime includes the setup and evaluation instructions under `xiaozhi_patch/` and `evaluation/README.md`. Frozen inputs and reference scores are under `evaluation/v1/` and `evaluation/baselines/`. The paired results and measurement limits are in `evaluation/RESULTS.md`.
