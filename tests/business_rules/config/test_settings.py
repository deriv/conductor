"""Test suite for Business Rules Agent Settings."""

import pytest
from pydantic import ValidationError
from pydantic_settings import SettingsConfigDict

from business_rules.config.settings import Settings

# Define constants for magic numbers
DEFAULT_MAX_CONTEXT_TOKENS = 150_000
DEFAULT_MAX_TOKEN_LENGTH = 100_000
DEFAULT_WEB_QUALITY_AUTOMATION_ENGINEER_MAX_RETRIES = 5
OVERRIDE_MAX_CONTEXT_TOKENS = 500
OVERRIDE_AGENT_TEMP = 0.7
OVERRIDE_MAX_TOKEN_LENGTH = 999
OVERRIDE_WEB_QUALITY_AUTOMATION_ENGINEER_MAX_RETRIES = 7


class TestSettings:
    """Test suite for Business Rules Agent Settings."""

    @pytest.fixture(autouse=True)
    def clear_env(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Fixture to clear relevant environment variables before each test.

        This ensures test isolation.
        """
        env_vars = [
            "MAX_CONTEXT_TOKENS",
            "MAX_TOKEN_LENGTH",
            "BUSINESS_RULES_AGENT_MODEL",
            "BUSINESS_RULES_AGENT_TEMPERATURE",
            "BUSINESS_RULES_AGENT_EXTRA_HEADERS",
            "WEB_QUALITY_AUTOMATION_ENGINEER_MAX_RETRIES",
            "GITHUB_ORG",
            "BUSINESS_RULES_GITHUB_REPOSITORY",
            "LOG_LEVEL",
            "ADK_BASE_URL",
            "ENVIRONMENT",
            "TEMP_PATH",
        ]
        for var in env_vars:
            monkeypatch.delenv(var, raising=False)

    @pytest.fixture(autouse=True)
    def mock_env_file(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Prevents Pydantic from reading the local .env file during tests.

        We monkeypatch the Settings.model_config to set env_file to None.
        This ensures Pydantic relies ONLY on defaults or explicit overrides
        provided in the tests.
        """
        monkeypatch.setattr(
            Settings, "model_config", SettingsConfigDict(env_file=None, extra="ignore")
        )

    def test_default_values(self) -> None:
        """Test that instantiation without env vars results in expected defaults."""
        settings = Settings()

        assert settings.MAX_CONTEXT_TOKENS == DEFAULT_MAX_CONTEXT_TOKENS  # nosec
        assert settings.MAX_TOKEN_LENGTH == DEFAULT_MAX_TOKEN_LENGTH  # nosec
        assert settings.BUSINESS_RULES_AGENT_MODEL == "code-junkie"  # nosec
        assert settings.BUSINESS_RULES_AGENT_TEMPERATURE == 0.0  # nosec
        assert settings.BUSINESS_RULES_AGENT_EXTRA_HEADERS == {}  # nosec
        assert (
            settings.WEB_QUALITY_AUTOMATION_ENGINEER_MAX_RETRIES
            == DEFAULT_WEB_QUALITY_AUTOMATION_ENGINEER_MAX_RETRIES
        )
        assert settings.GITHUB_ORG == ""  # nosec — defaults to empty; configure via GITHUB_ORG env var
        assert settings.LOG_LEVEL == "INFO"  # nosec
        assert settings.ADK_BASE_URL is None  # nosec
        assert settings.ENVIRONMENT == "development"  # nosec
        assert settings.TEMP_PATH == "/tmp"  # nosec

    def test_environment_variable_overrides(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Test that environment variables correctly override default values."""
        monkeypatch.setenv("MAX_CONTEXT_TOKENS", str(OVERRIDE_MAX_CONTEXT_TOKENS))
        monkeypatch.setenv("GITHUB_ORG", "my-test-org")
        monkeypatch.setenv("BUSINESS_RULES_AGENT_TEMPERATURE", str(OVERRIDE_AGENT_TEMP))
        monkeypatch.setenv(
            "WEB_QUALITY_AUTOMATION_ENGINEER_MAX_RETRIES",
            str(OVERRIDE_WEB_QUALITY_AUTOMATION_ENGINEER_MAX_RETRIES),
        )
        monkeypatch.setenv("LOG_LEVEL", "DEBUG")

        settings = Settings()

        assert settings.MAX_CONTEXT_TOKENS == OVERRIDE_MAX_CONTEXT_TOKENS  # nosec
        assert settings.GITHUB_ORG == "my-test-org"  # nosec
        assert settings.BUSINESS_RULES_AGENT_TEMPERATURE == OVERRIDE_AGENT_TEMP  # nosec
        assert (
            settings.WEB_QUALITY_AUTOMATION_ENGINEER_MAX_RETRIES
            == OVERRIDE_WEB_QUALITY_AUTOMATION_ENGINEER_MAX_RETRIES
        )  # nosec
        assert settings.LOG_LEVEL == "DEBUG"  # nosec

    def test_constructor_overrides(self) -> None:
        """Test that passing arguments to the constructor overrides everything."""
        settings = Settings(
            ENVIRONMENT="production", MAX_TOKEN_LENGTH=OVERRIDE_MAX_TOKEN_LENGTH
        )

        assert settings.ENVIRONMENT == "production"  # nosec
        assert settings.MAX_TOKEN_LENGTH == OVERRIDE_MAX_TOKEN_LENGTH  # nosec

    def test_optional_fields_handling(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Test that Optional fields allow None or actual values."""
        # Test when set
        monkeypatch.setenv("ADK_BASE_URL", "https://api.example.com")

        settings = Settings()
        assert settings.ADK_BASE_URL == "https://api.example.com"  # nosec

        # Test when not set (should rely on default None)
        monkeypatch.delenv("ADK_BASE_URL", raising=False)

        settings_default = Settings()
        assert settings_default.ADK_BASE_URL is None  # nosec

    def test_extra_headers_dictionary(self) -> None:
        """Test handling of the dictionary field."""
        new_headers = {"custom-header": "value"}

        settings = Settings(BUSINESS_RULES_AGENT_EXTRA_HEADERS=new_headers)

        assert settings.BUSINESS_RULES_AGENT_EXTRA_HEADERS == new_headers  # nosec
        # Ensure the default key is gone
        assert "anthropic-beta" not in settings.BUSINESS_RULES_AGENT_EXTRA_HEADERS  # nosec

    def test_invalid_type_validation(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Test that Pydantic raises validation errors for incorrect types."""
        monkeypatch.setenv("MAX_CONTEXT_TOKENS", "not-a-number")

        with pytest.raises(ValidationError) as excinfo:
            Settings()

        assert "MAX_CONTEXT_TOKENS" in str(excinfo.value)  # nosec
        assert "Input should be a valid integer" in str(excinfo.value)  # nosec

    def test_extra_arguments_ignored(self) -> None:
        """Test that 'extra=ignore' works."""
        try:
            settings = Settings(SOME_RANDOM_FIELD="should_be_ignored")  # type: ignore
        except ValidationError:
            pytest.fail("Settings raised ValidationError for extra fields")

        assert not hasattr(settings, "SOME_RANDOM_FIELD")  # nosec

    def test_boolean_casting(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Test numeric string casting."""
        monkeypatch.setenv("BUSINESS_RULES_AGENT_TEMPERATURE", "1")
        settings = Settings()
        assert settings.BUSINESS_RULES_AGENT_TEMPERATURE == 1.0  # nosec
        assert isinstance(settings.BUSINESS_RULES_AGENT_TEMPERATURE, float)  # nosec
