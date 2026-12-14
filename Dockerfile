# syntax=docker/dockerfile:1
# ============================================================================
# Single-stage image based on Ubuntu 24.04 (Noble).
# Playwright/browsers are no longer shipped here: code execution (including
# Playwright) is routed to the code-executor image (Dockerfile.executor), so
# this image only needs Python 3.12, Node.js, git, and an SSH client — all
# installed in the apt layer below.
# ============================================================================
FROM ubuntu:24.10@sha256:cdf755952ed117f6126ff4e65810bf93767d4c38f5c7185b50ec1f1078b464cc

# Portable ARM crypto avoids illegal instructions in virtualized CPU feature
# detection while retaining patched cryptography/OpenSSL releases.
ENV DEBIAN_FRONTEND=noninteractive \
    OPENSSL_armcap=0 \
    PYTHONUNBUFFERED=1 \
    UV_LINK_MODE=copy \
    UV_COMPILE_BYTECODE=1 \
    UV_PYTHON_DOWNLOADS=never \
    UV_PYTHON=3.12 \
    UV_HTTP_TIMEOUT=300 \
    NODE_PATH=/usr/local/lib/node_modules \
    NPM_CONFIG_CACHE=/tmp/.npm

# ---------------------------------------------------------------------------
# Single apt layer: build tools + runtime libs + Node.js 22 + Docker CLI +
# gh CLI + Atlas CLI + uv.
# --fix-missing prevents hard failures if a package is temporarily unreachable.
# ---------------------------------------------------------------------------
# The minimal Ubuntu base has no TLS certificate bundle. Bootstrap it from the
# signed release's main repository, then use HTTPS for the full package set.
# Limiting this first index to main avoids a stale security-mirror index.
RUN set -eu; \
    case "$(dpkg --print-architecture)" in \
        amd64) ca_mirror=http://archive.ubuntu.com/ubuntu ;; \
        *) ca_mirror=http://ports.ubuntu.com/ubuntu-ports ;; \
    esac; \
    printf 'deb [signed-by=/usr/share/keyrings/ubuntu-archive-keyring.gpg] %s noble main\n' \
        "$ca_mirror" > /tmp/ca-bootstrap.list; \
    apt-get -o Dir::Etc::sourcelist=/tmp/ca-bootstrap.list -o Dir::Etc::sourceparts=- \
        -o Acquire::Retries=5 update --error-on=any; \
    apt-get -o Dir::Etc::sourcelist=/tmp/ca-bootstrap.list -o Dir::Etc::sourceparts=- \
        install -y --no-install-recommends ca-certificates; \
    rm -f /tmp/ca-bootstrap.list

RUN --mount=type=cache,target=/var/cache/apt,sharing=locked \
    --mount=type=cache,target=/var/lib/apt,sharing=locked \
    rm -f /etc/apt/apt.conf.d/docker-clean && \
    printf 'Acquire::Retries "5";\nAcquire::http::Timeout "30";\nAcquire::https::Timeout "30";\n' \
        > /etc/apt/apt.conf.d/80-retries && \
    # One security.ubuntu.com backend served indexes whose Perl packages were
    # missing. Use the existing Azure mirror for both signed suites on amd64.
    sed -E -i 's@http://(archive[.]ubuntu[.]com|security[.]ubuntu[.]com)@https://azure.archive.ubuntu.com@g; s@http://ports[.]ubuntu[.]com@https://ports.ubuntu.com@g' \
        /etc/apt/sources.list.d/ubuntu.sources && \
    # Ubuntu mirrors intermittently time out from Cloud Build. Without
    # --error-on=any, apt-get update exits 0 on partial fetches (warnings only),
    # leaving an empty main-archive index and no install candidates. Retry once,
    # then fall back to the primary archive before giving up.
    apt-get update --error-on=any || { \
        echo "apt-get update failed; retrying in 10s..."; \
        sleep 10; \
        apt-get update --error-on=any || { \
            echo "Azure mirror unreachable; falling back to archive.ubuntu.com"; \
            sed -i 's|https://azure.archive.ubuntu.com/ubuntu|https://archive.ubuntu.com/ubuntu|g' \
                /etc/apt/sources.list.d/ubuntu.sources; \
            apt-get update --error-on=any; \
        }; \
    } && \
    apt-get install -y --only-upgrade openssl libssl3t64 && \
    apt-get install -y --no-install-recommends --fix-missing \
        gcc g++ build-essential libpq-dev libc6-dev linux-libc-dev \
        libpq5 python3 python3-pip python3-venv python3-dev \
        git openssh-client ca-certificates curl wget gnupg lsb-release \
        libjemalloc2 && \
    mkdir -p /etc/apt/keyrings && \
    curl -fsSL https://download.docker.com/linux/ubuntu/gpg | gpg --dearmor -o /etc/apt/keyrings/docker.gpg && \
    echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.gpg] https://download.docker.com/linux/ubuntu $(lsb_release -cs) stable" > /etc/apt/sources.list.d/docker.list && \
    wget -nv -O /etc/apt/keyrings/githubcli-archive-keyring.gpg https://cli.github.com/packages/githubcli-archive-keyring.gpg && \
    chmod go+r /etc/apt/keyrings/githubcli-archive-keyring.gpg && \
    echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/githubcli-archive-keyring.gpg] https://cli.github.com/packages stable main" > /etc/apt/sources.list.d/github-cli.list && \
    curl -fsSL https://deb.nodesource.com/gpgkey/nodesource-repo.gpg.key | gpg --dearmor -o /etc/apt/keyrings/nodesource.gpg && \
    chmod go+r /etc/apt/keyrings/nodesource.gpg && \
    echo "deb [signed-by=/etc/apt/keyrings/nodesource.gpg] https://deb.nodesource.com/node_22.x nodistro main" > /etc/apt/sources.list.d/nodesource.list && \
    apt-get update && \
    apt-get install -y --no-install-recommends docker-ce-cli gh nodejs && \
    pip install --break-system-packages --no-cache-dir uv==0.8.15


# ── Atlas CLI ────────────────────────────────────────────────────────────────
# Pinned version, verified against digests committed in this repo. The upstream
# `curl https://atlasgo.sh | sh` installer resolves to whatever "latest" is at
# build time and runs an unverified remote script as root.
ARG ATLAS_VERSION=v0.37.0
ARG ATLAS_SHA256_AMD64=65bf0cb9e569c5c98e1936d0b93b2f72dfc85121815c5a442e074f95dace50c4
ARG ATLAS_SHA256_ARM64=beeb439874b7033047665df4d9e47db50cb26d4bde31c3fa637e692968e4cdcb
RUN set -eux; \
    arch="$(dpkg --print-architecture)"; \
    case "$arch" in \
        amd64) expected="$ATLAS_SHA256_AMD64" ;; \
        arm64) expected="$ATLAS_SHA256_ARM64" ;; \
        *) echo "unsupported architecture: $arch" >&2; exit 1 ;; \
    esac; \
    curl -fsSL -o /tmp/atlas "https://release.ariga.io/atlas/atlas-linux-${arch}-${ATLAS_VERSION}"; \
    echo "${expected}  /tmp/atlas" | sha256sum -c -; \
    install -m 0755 /tmp/atlas /usr/local/bin/atlas; \
    rm -f /tmp/atlas; \
    atlas version

# ---------------------------------------------------------------------------
# jemalloc as the process allocator. glibc malloc fragments heavily in this
# long-lived Python server: freed memory stays in per-thread arenas and RSS
# plateaus at the historical high-water mark instead of returning to the
# kernel (observed as a flat ~80%-of-limit RSS line in Datadog). jemalloc
# reclaims dirty pages aggressively and is at least as fast for CPython
# allocation patterns. PYTHONMALLOC=malloc routes CPython's small-object
# allocator through malloc (i.e. jemalloc) instead of pymalloc arenas.
# The symlink makes the preload path arch-agnostic
# (amd64: x86_64-linux-gnu, arm64: aarch64-linux-gnu); fail the build if
# the library path ever moves so this doesn't silently become a no-op.
# Rollback without a rebuild: set LD_PRELOAD="" (and optionally
# PYTHONMALLOC=pymalloc) in the Deployment env.
# ---------------------------------------------------------------------------
RUN JEMALLOC_SO="/usr/lib/$(uname -m)-linux-gnu/libjemalloc.so.2" && \
    test -f "${JEMALLOC_SO}" && \
    ln -sf "${JEMALLOC_SO}" /usr/local/lib/libjemalloc-preload.so

ENV LD_PRELOAD=/usr/local/lib/libjemalloc-preload.so \
    PYTHONMALLOC=malloc

# ---------------------------------------------------------------------------
# k6 load-testing binary — installed directly from GitHub releases so it
# works on both amd64 and arm64 without relying on the k6 apt repo.
# ---------------------------------------------------------------------------
RUN K6_VERSION=0.57.0 && \
    ARCH=$(dpkg --print-architecture) && \
    curl -fsSL "https://github.com/grafana/k6/releases/download/v${K6_VERSION}/k6-v${K6_VERSION}-linux-${ARCH}.tar.gz" \
        -o /tmp/k6.tar.gz && \
    tar -xzf /tmp/k6.tar.gz -C /tmp && \
    mv "/tmp/k6-v${K6_VERSION}-linux-${ARCH}/k6" /usr/local/bin/k6 && \
    chmod +x /usr/local/bin/k6 && \
    rm -rf /tmp/k6.tar.gz "/tmp/k6-v${K6_VERSION}-linux-${ARCH}"

# ---------------------------------------------------------------------------
# System prep: replace the pre-baked uid-1000 user (`ubuntu` on Noble) with
# appuser, create required directories.
# ---------------------------------------------------------------------------
RUN existing_uid1000="$(getent passwd 1000 | cut -d: -f1)" && \
    if [ -n "$existing_uid1000" ]; then userdel -rf "$existing_uid1000" 2>/dev/null || true; fi && \
    rm -rf /home/ubuntu && \
    useradd -m -s /bin/bash -u 1000 appuser && \
    mkdir -p /home/appuser/.cache /home/appuser/.npm /home/appuser/.config \
             /tmp/.npm && \
    chown -R appuser:appuser /home/appuser /tmp/.npm

WORKDIR /app
RUN chown appuser:appuser /app

# Copy manifest files before source so the deps layer is cached independently.
COPY --chown=appuser:appuser pyproject.toml uv.lock ./

USER appuser

# Phase 1: install dependencies only (layer re-used when lockfile is unchanged).
# All dependencies come from PyPI, so no SSH key or private Git access is needed
# at build time. Only github.com's public host key is recorded here; an SSH
# deploy key (if you need `git@github.com:` clones at runtime) must be mounted
# at /home/appuser/.ssh/id_ed25519 when the container starts (k8s Secret or a
# compose volume) — never pass private keys as build args.
# The retry empties the cache mount first: a persistent cache can keep a wheel
# pointer whose unpacked archive-v0 entry is gone (interrupted build or /var/tmp
# cleanup), and uv trusts the pointer and fails the build outright. `uv cache
# clean` cannot be used here — it removes the cache directory, which is the
# mount point itself (EBUSY).
RUN --mount=type=cache,target=/home/appuser/.cache/uv,uid=1000,gid=1000,sharing=locked \
    mkdir -p /home/appuser/.ssh && chmod 700 /home/appuser/.ssh && \
    ssh-keyscan github.com >> /home/appuser/.ssh/known_hosts && \
    chmod 644 /home/appuser/.ssh/known_hosts && \
    { uv sync --frozen --no-install-project || \
      { find /home/appuser/.cache/uv -mindepth 1 -maxdepth 1 -exec rm -rf {} + && \
        uv sync --frozen --no-install-project; }; }

# Phase 2: copy application source, then complete the sync.
COPY --chown=appuser:appuser . .
RUN --mount=type=cache,target=/home/appuser/.cache/uv,uid=1000,gid=1000,sharing=locked \
    { uv sync --frozen || \
      { find /home/appuser/.cache/uv -mindepth 1 -maxdepth 1 -exec rm -rf {} + && \
        uv sync --frozen; }; }

# Pin git's SSH invocation to the explicit (runtime-mounted) key path. HOME=/tmp
# (set below) so ssh's default lookup would miss /home/appuser/.ssh/. The k8s
# ConfigMap overrides this; docker-compose leaves it to this default. When no
# key is mounted, SSH clones simply fail; HTTPS + GitHub App tokens still work.
ENV GIT_SSH_COMMAND="ssh -i /home/appuser/.ssh/id_ed25519 -o UserKnownHostsFile=/home/appuser/.ssh/known_hosts -o StrictHostKeyChecking=no"

USER root

RUN chmod -R 755 /app

# ============================================================================
# SECURITY: OS-LEVEL RESTRICTIONS + /tmp-only lockdown
# NOTE: `/sbin`, `/bin`, `/lib*` are symlinks to /usr/* on usrmerge distros
# (Ubuntu 24.04). Do not strip `o-rx` from `/sbin` or `/usr/sbin` becomes
# un-traversable for appuser.
# ============================================================================
RUN set +e; \
    rm -rf /etc/shadow- /etc/gshadow- /etc/passwd- /etc/group-; \
    chmod 000 /etc/shadow /etc/gshadow /etc/sudoers 2>/dev/null; \
    rm -f /bin/mount /bin/umount /sbin/mount /sbin/umount 2>/dev/null; \
    for p in /etc/.blocked /root/.blocked /boot/.blocked /dev/.blocked; do \
        touch "$p" 2>/dev/null && chmod 000 "$p" 2>/dev/null; \
    done; \
    chmod 644 /etc/passwd /etc/group 2>/dev/null; \
    chmod 700 /boot /root /var 2>/dev/null; \
    chmod 755 /bin /sbin /usr/bin /usr/sbin /usr/local/bin /opt 2>/dev/null; \
    chmod o-rx /boot /media /mnt /root /run /srv /var /opt 2>/dev/null; \
    chmod 1777 /tmp && chmod o+rx /opt; \
    mkdir -p /etc/apparmor.d && \
    echo 'profile block-paths flags=(attach_disconnected) { deny /etc/** w, deny /root/** rw, deny /var/** w, deny /proc/** w, deny /sys/** w, /tmp/** rw, }' > /etc/apparmor.d/block-paths

# Fail the build if appuser can't traverse /usr/sbin.
RUN su appuser -s /bin/sh -c 'test -x /usr/sbin/' \
    || (echo "ERROR: appuser cannot traverse /usr/sbin"; \
        ls -ld /sbin /usr/sbin; exit 1)

# Force all tools (gh, Python, Node) to treat /tmp as their home/cache.
ENV TMPDIR=/tmp \
    TEMP=/tmp \
    HOME=/tmp \
    XDG_CACHE_HOME=/tmp/.cache-appuser \
    XDG_CONFIG_HOME=/tmp/.config-appuser \
    XDG_DATA_HOME=/tmp/.data-appuser

COPY --chown=root:root entrypoint.sh /usr/local/bin/entrypoint.sh
RUN chmod 755 /usr/local/bin/entrypoint.sh

USER appuser

ENTRYPOINT ["/usr/local/bin/entrypoint.sh"]
CMD ["uv", "run", "--frozen", "adk", "web", "--host=0.0.0.0"]
