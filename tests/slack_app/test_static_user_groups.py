"""Built-in email-list group lookup used when no identity provider is set."""

from slack_app.clients.static_user_groups import (
    STATIC_READ_GROUP,
    STATIC_WRITE_GROUP,
    StaticUserGroups,
)


def _groups() -> StaticUserGroups:
    return StaticUserGroups(
        write_emails=["Lead@Example.com", " "],
        read_emails=["viewer@example.com"],
    )


def test_write_user_gets_write_and_read_groups() -> None:
    assert _groups().get_user_groups_by_email("lead@example.com") == [  # nosec
        STATIC_WRITE_GROUP,
        STATIC_READ_GROUP,
    ]


def test_matching_is_case_and_whitespace_insensitive() -> None:
    assert STATIC_WRITE_GROUP in _groups().get_user_groups_by_email(  # nosec
        "  LEAD@example.COM "
    )


def test_read_user_gets_read_group_only() -> None:
    assert _groups().get_user_groups_by_email("viewer@example.com") == [  # nosec
        STATIC_READ_GROUP
    ]


def test_unlisted_and_empty_emails_get_no_groups() -> None:
    groups = _groups()
    assert groups.get_user_groups_by_email("stranger@example.com") == []  # nosec
    assert groups.get_user_groups_by_email("") == []  # nosec
