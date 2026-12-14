# syntax=docker/dockerfile:1
# ============================================================================
# Slack bot image — lightweight Python service.
# No Playwright, Node.js, Docker CLI, gh CLI, or Atlas CLI needed.
# All dependencies are from PyPI; no SSH or private Git access is required.
# Build context must be the repo root:
#   docker build -f slack_app/Dockerfile .
# ============================================================================

# ============================================================================
# Stage 1 — builder
# Installs Python dependencies using the slack_app-specific lock file.
# Only slack_app/ and src/ are copied, keeping the image small and the
# dependency layer decoupled from the rest of the monorepo.
# ============================================================================
FROM python:3.13-slim@sha256:e48f59cdba69a3cbd9ed2cf0f348d90d45a8d350d98134cf1070bc106ee9ed90 AS builder

ENV DEBIAN_FRONTEND=noninteractive \
    PYTHONUNBUFFERED=1 \
    UV_LINK_MODE=copy \
    UV_COMPILE_BYTECODE=1 \
    UV_PYTHON_DOWNLOADS=never \
    UV_PYTHON=3.13 \
    UV_HTTP_TIMEOUT=300

RUN --mount=type=cache,target=/var/cache/apt,sharing=locked \
    --mount=type=cache,target=/var/lib/apt,sharing=locked \
    rm -f /etc/apt/apt.conf.d/docker-clean && \
    apt-get update && \
    apt-get install -y --no-install-recommends ca-certificates && \
    pip install --no-cache-dir --break-system-packages uv==0.8.15 && \
    existing_uid1000="$(getent passwd 1000 | cut -d: -f1)" && \
    if [ -n "$existing_uid1000" ]; then userdel -rf "$existing_uid1000" 2>/dev/null || true; fi && \
    useradd -m -s /bin/bash -u 1000 appuser

WORKDIR /app
RUN chown appuser:appuser /app

# Copy the slack_app-specific manifests (not the root project's files).
# This layer is re-used whenever the lock file is unchanged, even when
# application source code is modified.
COPY --chown=appuser:appuser slack_app/pyproject.toml slack_app/uv.lock ./

USER appuser

# Phase 1: install dependencies only (layer re-used when lockfile is unchanged).
# The retry empties the cache mount first: a persistent cache can keep a wheel
# pointer whose unpacked archive-v0 entry is gone (interrupted build or /var/tmp
# cleanup), and uv trusts the pointer and fails the build outright. `uv cache
# clean` cannot be used here — it removes the cache directory, which is the
# mount point itself (EBUSY).
RUN --mount=type=cache,target=/home/appuser/.cache/uv,uid=1000,gid=1000,sharing=locked \
    { uv sync --frozen --no-install-project || \
      { find /home/appuser/.cache/uv -mindepth 1 -maxdepth 1 -exec rm -rf {} + && \
        uv sync --frozen --no-install-project; }; }

# Phase 2: copy only the source directories the slack_app actually imports.
COPY --chown=appuser:appuser slack_app/ ./slack_app/
COPY --chown=appuser:appuser src/ ./src/
COPY --chown=appuser:appuser LICENSE THIRD_PARTY_NOTICES.md ./
RUN --mount=type=cache,target=/home/appuser/.cache/uv,uid=1000,gid=1000,sharing=locked \
    { uv sync --frozen || \
      { find /home/appuser/.cache/uv -mindepth 1 -maxdepth 1 -exec rm -rf {} + && \
        uv sync --frozen; }; }

# ============================================================================
# Stage 2 — runtime
# Slim production image: no compilers, no build headers.
# ============================================================================
FROM python:3.13-slim@sha256:e48f59cdba69a3cbd9ed2cf0f348d90d45a8d350d98134cf1070bc106ee9ed90 AS runtime

# Use portable ARM crypto paths: virtualized ARM CPUs can misreport features.
# This preserves current OpenSSL security fixes without illegal instructions.
ENV DEBIAN_FRONTEND=noninteractive \
    OPENSSL_armcap=0 \
    PYTHONUNBUFFERED=1 \
    UV_PYTHON=3.13 \
    UV_PYTHON_DOWNLOADS=never \
    TMPDIR=/tmp \
    TEMP=/tmp \
    HOME=/tmp \
    XDG_CACHE_HOME=/tmp/.cache \
    XDG_CONFIG_HOME=/tmp/.config \
    XDG_DATA_HOME=/tmp/.local/share

RUN --mount=type=cache,target=/var/cache/apt,sharing=locked \
    --mount=type=cache,target=/var/lib/apt,sharing=locked \
    rm -f /etc/apt/apt.conf.d/docker-clean && \
    apt-get update && \
    apt-get install -y --no-install-recommends ca-certificates && \
    existing_uid1000="$(getent passwd 1000 | cut -d: -f1)" && \
    if [ -n "$existing_uid1000" ]; then userdel -rf "$existing_uid1000" 2>/dev/null || true; fi && \
    useradd -m -s /bin/bash -u 1000 appuser && \
    mkdir -p /home/appuser/.cache /home/appuser/.config \
             /tmp/.cache /tmp/.config && \
    chown -R appuser:appuser /home/appuser /tmp/.cache /tmp/.config

# Bring the self-contained uv binaries across from the builder stage.
COPY --from=builder /usr/local/bin/uv /usr/local/bin/uv
COPY --from=builder /usr/local/bin/uvx /usr/local/bin/uvx

# ---------------------------------------------------------------------------
# Copy prebuilt app + virtualenv from builder.
# Owned by root for immutability: appuser can read/execute but not modify.
# ---------------------------------------------------------------------------
WORKDIR /app
COPY --from=builder --chown=root:root /app /app
RUN chmod -R 755 /app

# ============================================================================
# SECURITY: minimal OS-level restrictions.
# ============================================================================
RUN set +e; \
    rm -rf /etc/shadow- /etc/gshadow- /etc/passwd- /etc/group-; \
    chmod 000 /etc/shadow /etc/gshadow /etc/sudoers 2>/dev/null; \
    chmod 644 /etc/passwd /etc/group 2>/dev/null; \
    chmod 700 /boot /root /var 2>/dev/null; \
    chmod 755 /bin /sbin /usr/bin /usr/sbin /usr/local/bin /opt 2>/dev/null; \
    chmod o-rx /boot /media /mnt /root /run /srv /var /opt 2>/dev/null; \
    chmod 1777 /tmp

USER appuser

HEALTHCHECK --interval=30s --timeout=10s --start-period=15s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://localhost:8080/health', timeout=5)" || exit 1

CMD ["uv", "run", "--frozen", "python", "-m", "slack_app.app"]
