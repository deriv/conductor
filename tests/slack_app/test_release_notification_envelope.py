"""Release-notification DATA_START/DATA_END envelope includes sender ids."""

from slack_app.handlers.event_handler import SlackEventHandler


def test_wrap_release_notification_includes_user_and_bot_id() -> None:
    wrapped = SlackEventHandler._wrap_release_notification(
        "Release version: 1 — has been released to production",
        user_id="U0BOTUSER",
        bot_id="B0000000011",
    )
    assert "user_id=U0BOTUSER" in wrapped  # nosec
    assert "bot_id=B0000000011" in wrapped  # nosec
    assert "sender_id=B0000000011" in wrapped  # nosec
    assert "DATA_START\nRelease version: 1" in wrapped  # nosec
    assert "DATA_END" in wrapped  # nosec


def test_wrap_release_notification_sender_id_falls_back_to_user() -> None:
    wrapped = SlackEventHandler._wrap_release_notification(
        "staging release",
        user_id="U0TESTUSER",
        bot_id=None,
    )
    assert "user_id=U0TESTUSER" in wrapped  # nosec
    assert "bot_id=" not in wrapped  # nosec
    assert "sender_id=U0TESTUSER" in wrapped  # nosec


def test_wrap_release_notification_escapes_angle_brackets() -> None:
    wrapped = SlackEventHandler._wrap_release_notification(
        "hi <@U123>",
        user_id="U1",
    )
    assert "<@U123>" not in wrapped  # nosec
    assert "\uff1c@U123\uff1e" in wrapped  # nosec
