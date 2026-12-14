"""Tests for Playwright geo detection used by TestMu layout guards."""

from src.tools.playwright_geo_scan import content_has_playwright_geolocation


def test_detects_geolocation_context_option() -> None:
    assert content_has_playwright_geolocation(  # nosec
        "use: { geolocation: { latitude: 0, longitude: 0 }, permissions: ['geolocation'] }"
    )


def test_detects_set_geolocation_call() -> None:
    assert content_has_playwright_geolocation(  # nosec
        "await context.setGeolocation({ latitude: 1, longitude: 2 });"
    )


def test_clean_config_passes() -> None:
    clean = """
export default defineConfig({
  use: { viewport: { width: 430, height: 932 } },
});
"""
    assert not content_has_playwright_geolocation(clean)  # nosec
