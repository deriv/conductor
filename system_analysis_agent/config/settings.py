"""Configuration settings for the incident investigation agent.

This module re-exports settings from the centralized src.config.settings.
All settings are managed centrally in src/config/settings.py.
"""

from src.config.settings import Settings, settings

__all__ = ["Settings", "settings"]
