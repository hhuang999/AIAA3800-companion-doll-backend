FROM python:3.10-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1
WORKDIR /app

RUN apt-get update && apt-get install -y --no-install-recommends \
    git ffmpeg libopus0 libsndfile1 libgomp1 libglib2.0-0 libgl1 \
    && rm -rf /var/lib/apt/lists/*

COPY companion/ companion/
COPY xiaozhi_patch/ xiaozhi_patch/
COPY scripts/run_xiaozhi.py scripts/run_xiaozhi.py
COPY deploy/ deploy/

# The checked-in lock was generated on Windows; omit only Windows-only packages.
RUN sed '/^pyreadline3==/d; /^pywin32==/d; /^win32-setctime==/d' \
    xiaozhi_patch/requirements.lock > /tmp/requirements-linux.txt \
    && python -m pip install --upgrade pip \
    && python -m pip install --index-url https://download.pytorch.org/whl/cpu \
       torch==2.2.2 torchaudio==2.2.2 \
    && python -m pip install -r /tmp/requirements-linux.txt \
    && python -m pip install --no-deps -e ./companion

RUN git clone --filter=blob:none --no-checkout \
    https://github.com/xinnan-tech/xiaozhi-esp32-server.git vendor/xiaozhi-esp32-server \
    && git -C vendor/xiaozhi-esp32-server checkout 92337881a7b6553614b47e137a774d02bf40512f \
    && python xiaozhi_patch/apply.py vendor/xiaozhi-esp32-server --apply

EXPOSE 8000 8004
CMD ["python", "-m", "deploy.run_voice"]
