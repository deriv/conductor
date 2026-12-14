"""Tests for missing label-target detection."""

from src.browser.auth_form_health import (
    detect_broken_auth_labels_from_html,
    format_auth_health_warning,
)

FORM_BEFORE_CONTROL = """
<form>
  <label for="email">Email</label>
  <button type="submit">Continue</button>
</form>
"""

FORM_AFTER_CONTROL = """
<form>
  <label for="email">Email</label>
  <input id="email" type="email">
  <button type="submit">Continue</button>
</form>
"""


class TestDetectBrokenAuthLabels:
    def test_detects_missing_control(self):
        broken = detect_broken_auth_labels_from_html(FORM_BEFORE_CONTROL)
        assert ("email", "Email") in broken

    def test_no_broken_labels_after_control_exists(self):
        broken = detect_broken_auth_labels_from_html(FORM_AFTER_CONTROL)
        assert broken == []


class TestFormatAuthHealthWarning:
    def test_names_the_missing_control(self):
        warning = format_auth_health_warning(
            [("email", "Email")],
            page_url="https://your-app.com/login",
        )
        assert "CONTROL NOT IN THE PAGE" in warning
        assert "missing #email" in warning
        assert "https://your-app.com/login" in warning

    def test_empty_when_nothing_is_missing(self):
        assert format_auth_health_warning([]) == ""
