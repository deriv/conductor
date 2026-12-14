#!/bin/bash
set -e

# ============================================================================
# Entrypoint Script — Git configuration + GCP credentials
# ============================================================================
# Environment Variables:
#   - GITHUB_USERNAME: GitHub username for git commits
#   - GIT_USER_EMAIL: Email address for git commits
# ============================================================================

# ---------------------------------------------------------------------------
# 1. Materialise GCP service account key from env var to a file
# ---------------------------------------------------------------------------
# Cloud Run / Heroku-style pattern: the JSON content is delivered via the
# GOOGLE_APPLICATION_CREDENTIALS_JSON env var (kept in the secret store), and
# this entrypoint writes it to GOOGLE_APPLICATION_CREDENTIALS so the Google
# SDKs can load it via Application Default Credentials.
#
# /tmp is a tmpfs in this image, so the key file is wiped when the container
# stops and never persists to disk.  chmod 600 ensures only appuser can read it.
if [ -n "${GOOGLE_APPLICATION_CREDENTIALS_JSON:-}" ]; then
    : "${GOOGLE_APPLICATION_CREDENTIALS:=/tmp/google/service-account.json}"
    export GOOGLE_APPLICATION_CREDENTIALS

    _gac_dir="$(dirname "${GOOGLE_APPLICATION_CREDENTIALS}")"
    mkdir -p "${_gac_dir}"

    umask 077
    printf '%s' "${GOOGLE_APPLICATION_CREDENTIALS_JSON}" > "${GOOGLE_APPLICATION_CREDENTIALS}"
    chmod 600 "${GOOGLE_APPLICATION_CREDENTIALS}"

    unset GOOGLE_APPLICATION_CREDENTIALS_JSON

    echo "GCP service account key written to ${GOOGLE_APPLICATION_CREDENTIALS}."
elif [ -n "${GOOGLE_APPLICATION_CREDENTIALS:-}" ] && [ ! -f "${GOOGLE_APPLICATION_CREDENTIALS}" ]; then
    echo "WARNING: GOOGLE_APPLICATION_CREDENTIALS=${GOOGLE_APPLICATION_CREDENTIALS} but no file at that path and GOOGLE_APPLICATION_CREDENTIALS_JSON is empty. Google SDK calls will fail unless ADC/Workload Identity is available."
fi

# ---------------------------------------------------------------------------
# 2. TestMu MCP CLI (pre-installed in the image at build time)
# ---------------------------------------------------------------------------
if command -v testmu-mcp-server >/dev/null 2>&1; then
    echo "TestMu MCP server: $(command -v testmu-mcp-server)"
elif [ -n "${TESTMU_USERNAME:-}" ] && [ -n "${TESTMU_ACCESS_KEY:-}" ]; then
    echo "WARNING: testmu-mcp-server not on PATH; set TESTMU_MCP_SERVER_COMMAND or rebuild the image."
fi

# ---------------------------------------------------------------------------
# 3. Configure git credentials (optional — only for services using git)
# ---------------------------------------------------------------------------
if [ -z "${GITHUB_USERNAME}" ] || [ -z "${GIT_USER_EMAIL}" ]; then
    echo "WARNING: GITHUB_USERNAME or GIT_USER_EMAIL environment variable is not set"
    echo "Git configuration will be skipped (this is OK for services that don't use git)"
else
    echo "Configuring git credentials..."
    git config --global user.name "${GITHUB_USERNAME}"
    git config --global user.email "${GIT_USER_EMAIL}"

    echo "Git configured with:"
    echo "  user.name: $(git config --global user.name)"
    echo "  user.email: $(git config --global user.email)"
fi

# ---------------------------------------------------------------------------
# 4. Execute the main command
# ---------------------------------------------------------------------------
echo "Starting application..."
exec "$@"
