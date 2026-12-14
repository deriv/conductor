"""Executor-local settings loaded from environment variables.

The code-executor image ships without ``src/`` (see ``Dockerfile.executor``),
so it cannot import ``src.config.settings``. Keep this module self-contained.
"""

from __future__ import annotations

import os
from dataclasses import dataclass


def _int_env(name: str, default: str) -> int:
    return int(os.environ.get(name, default))


@dataclass
class Settings:
    CODE_EXECUTOR_WORKSPACE_PATH: str
    CODE_EXECUTOR_SECRET: str
    CODE_EXECUTOR_SESSION_TTL_MINUTES: int
    CODE_EXECUTOR_MAX_COMMAND_TIMEOUT_SECONDS: int
    CODE_EXECUTOR_DEFAULT_COMMAND_TIMEOUT_SECONDS: int
    CODE_EXECUTOR_MAX_CONCURRENT_EXECUTES: int
    GITHUB_USERNAME: str
    GIT_USER_EMAIL: str
    LOG_LEVEL: str


settings = Settings(
    CODE_EXECUTOR_WORKSPACE_PATH=os.environ.get(
        "CODE_EXECUTOR_WORKSPACE_PATH", "/workspace"
    ),
    CODE_EXECUTOR_SECRET=os.environ.get("CODE_EXECUTOR_SECRET", ""),
    CODE_EXECUTOR_SESSION_TTL_MINUTES=_int_env(
        "CODE_EXECUTOR_SESSION_TTL_MINUTES", "480"
    ),
    CODE_EXECUTOR_MAX_COMMAND_TIMEOUT_SECONDS=_int_env(
        "CODE_EXECUTOR_MAX_COMMAND_TIMEOUT_SECONDS", "3600"
    ),
    CODE_EXECUTOR_DEFAULT_COMMAND_TIMEOUT_SECONDS=_int_env(
        "CODE_EXECUTOR_DEFAULT_COMMAND_TIMEOUT_SECONDS", "300"
    ),
    CODE_EXECUTOR_MAX_CONCURRENT_EXECUTES=_int_env(
        "CODE_EXECUTOR_MAX_CONCURRENT_EXECUTES", "32"
    ),
    GITHUB_USERNAME=os.environ.get("GITHUB_USERNAME", ""),
    GIT_USER_EMAIL=os.environ.get("GIT_USER_EMAIL", ""),
    LOG_LEVEL=os.environ.get("LOG_LEVEL", "INFO"),
)
