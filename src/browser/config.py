"""Browser configuration management."""

from typing import Any


class BrowserConfig:
    """Browser configuration manager."""

    def __init__(self, config: dict[str, Any] | None = None) -> None:
        """Initialize browser config.

        Args:
            config: Configuration dictionary

        """
        self.config = config or {}

    def resolve_browser_base_url(
        self,
        target: str | None = None,
        sandbox_bridge_url: str | None = None,
        allow_host_control: bool | None = None,
    ) -> str | None:
        """Resolve the base URL for browser control.

        Args:
            target: Target type (sandbox/host/node)
            sandbox_bridge_url: URL for sandbox browser
            allow_host_control: Whether host control is allowed

        Returns:
            Base URL or None for local

        Raises:
            ValueError: If configuration is invalid

        """
        normalized_sandbox = (sandbox_bridge_url or "").strip()
        resolved_target = target or ("sandbox" if normalized_sandbox else "host")

        if resolved_target == "sandbox":
            if not normalized_sandbox:
                raise ValueError(
                    "Sandbox browser is unavailable. Enable sandbox browser "
                    'or use target="host" if allowed.'
                )
            return normalized_sandbox.rstrip("/")

        if allow_host_control is False:
            raise ValueError("Host browser control is disabled by sandbox policy.")

        browser_enabled = self.config.get("browser", {}).get("enabled", True)
        if not browser_enabled:
            raise ValueError(
                "Browser control is disabled. Set browser.enabled=true in config."
            )

        return None

    @property
    def control_port(self) -> int:
        """Get browser control port."""
        return self.config.get("browser", {}).get("controlPort", 18788)

    @property
    def enabled(self) -> bool:
        """Check if browser is enabled."""
        return self.config.get("browser", {}).get("enabled", True)

    def get_snapshot_defaults(self) -> dict[str, Any]:
        """Get snapshot default settings."""
        return self.config.get("browser", {}).get("snapshotDefaults", {})
