# Factory standard image, synced into every capability package.
# Capability differences live in requirements.txt / kernel/ / schemas.py.
FROM python:3.12-slim

# pip via the aliyun mirror
ENV PIP_INDEX_URL=https://mirrors.aliyun.com/pypi/simple/ \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

# opencv-python (transitive via rapidocr) requires GUI system libs
RUN apt-get update && apt-get install -y --no-install-recommends     libgl1 libglib2.0-0 libxcb1     && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --no-cache-dir --prefer-binary -r requirements.txt

COPY schemas.py capability.yaml ./
COPY kernel/ kernel/
COPY framework/ framework/
COPY service.py ./

RUN useradd --system --uid 10002 capsrv && chown -R capsrv /app
USER 10002
# bentoml writes to $HOME at startup; point it somewhere writable
ENV HOME=/tmp

EXPOSE 3000

# KERNEL / CAP_* / CAP_USAGE_* env vars are injected by the Deployment
CMD ["bentoml", "serve", "service:CapabilityService", "--port", "3000"]
