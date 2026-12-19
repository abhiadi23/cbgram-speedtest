# syntax=docker/dockerfile:1

# ---------- Stage 1: build the Python wheels (cbcrypto is a Rust extension) ----------
FROM python:3.12-slim-bookworm AS builder

ENV DEBIAN_FRONTEND=noninteractive \
    PIP_NO_CACHE_DIR=1 \
    PATH=/root/.cargo/bin:$PATH

RUN apt-get update && apt-get install -y --no-install-recommends \
        git build-essential pkg-config curl ca-certificates \
    && rm -rf /var/lib/apt/lists/*

# Rust toolchain (needed by maturin to build cbcrypto)
RUN curl -sSf https://sh.rustup.rs | sh -s -- -y --profile minimal

WORKDIR /build
COPY requirements.txt .
RUN pip install --upgrade pip wheel \
    && pip wheel -r requirements.txt -w /wheels


# ---------- Stage 2: runtime ----------
FROM python:3.12-slim-bookworm

ARG TARGETARCH
# Release tag of https://github.com/abhiadi23/N-m3u8dl-multi to bundle
ARG NRE_REPO=abhiadi23/N-m3u8dl-multi
ARG NRE_TAG=v0.6.1-cb3

ENV DEBIAN_FRONTEND=noninteractive \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

# ffmpeg: N_m3u8DL-RE uses it for merging/muxing. curl/tar: fetch the binary below.
RUN apt-get update && apt-get install -y --no-install-recommends \
        ffmpeg ca-certificates curl tar \
    && rm -rf /var/lib/apt/lists/*

# Install N_m3u8DL-RE (multi-format fork) from the GitHub release.
# The asset name contains a build date, so it is looked up from the release page.
RUN set -eux; \
    case "${TARGETARCH:-$(dpkg --print-architecture)}" in \
        amd64|x86_64)  NRE_ARCH=linux-x64 ;; \
        arm64|aarch64) NRE_ARCH=linux-arm64 ;; \
        *) echo "Unsupported architecture: ${TARGETARCH}" >&2; exit 1 ;; \
    esac; \
    ASSET_PATH="$(curl -fsSL "https://github.com/${NRE_REPO}/releases/expanded_assets/${NRE_TAG}" \
        | grep -o "href=\"[^\"]*_${NRE_ARCH}_[^\"]*\.tar\.gz\"" | head -n1 | sed 's/^href="//; s/"$//')"; \
    test -n "$ASSET_PATH"; \
    curl -fsSL "https://github.com${ASSET_PATH}" -o /tmp/nre.tar.gz; \
    tar -xzf /tmp/nre.tar.gz -C /usr/local/bin N_m3u8DL-RE; \
    chmod +x /usr/local/bin/N_m3u8DL-RE; \
    rm /tmp/nre.tar.gz; \
    N_m3u8DL-RE --version

# cbgram looks here first, so it never needs to download the binary at runtime
ENV N_M3U8DL_RE_PATH=/usr/local/bin/N_m3u8DL-RE \
    CBGRAM_NO_AUTO_INSTALL=1

# Python deps (prebuilt in stage 1, so no compiler or Rust is needed here)
COPY --from=builder /wheels /wheels
RUN pip install --no-index --find-links=/wheels /wheels/*.whl && rm -rf /wheels

# Run as a non-root user
RUN useradd --create-home --uid 10001 bot
WORKDIR /app
COPY --chown=bot:bot bot.py .
RUN mkdir -p /app/downloads && chown -R bot:bot /app
USER bot

# API_ID, API_HASH, BOT_TOKEN, OWNER_ID are passed at run time (see .env.example)
CMD ["python", "bot.py"]
