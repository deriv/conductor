"""Configuration settings for the Release Automation agent.

Re-exports from the centralized src.config.settings.
All settings are managed centrally in src/config/settings.py.
"""

from src.config.settings import Settings, settings

__all__ = ["Settings", "settings"]
