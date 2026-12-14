"""Regression tests for Slack markdown URL bounding."""

from slack_app.formatters.markdown import bound_bare_urls, format_text_for_slack


def test_bound_bare_urls_strips_arrow_suffix() -> None:
    text = (
        "→ Filed: https://github.com/your-org/your-app/issues/1985_→ "
        "Auto-fix: https://example.com/run/1"
    )
    out = bound_bare_urls(text)
    assert (
        "[https://github.com/your-org/your-app/issues/1985]"
        "(https://github.com/your-org/your-app/issues/1985)_→ "
    ) in out
    assert "[https://example.com/run/1](https://example.com/run/1)" in out
    assert "issues/1985_→" not in out


def test_bound_bare_urls_strips_bold_markers() -> None:
    text = (
        "TestMu build: "
        "https://observability.testmu.com/projects/home-app/builds/1_"
        "**PR with all specs:** https://github.com/your-org/your-app/pull/1971"
    )
    out = bound_bare_urls(text)
    assert (
        "[https://observability.testmu.com/projects/home-app/builds/1]"
        "(https://observability.testmu.com/projects/home-app/builds/1)"
        "_**PR with all specs:** "
    ) in out
    assert "builds/1_" not in out  # trailing junk is outside the link target
    assert (
        "[https://github.com/your-org/your-app/pull/1971]"
        "(https://github.com/your-org/your-app/pull/1971)"
    ) in out


def test_bound_bare_urls_keeps_existing_markdown_links() -> None:
    text = "[Issue #1985](https://github.com/your-org/your-app/issues/1985) → Auto-fix"
    assert bound_bare_urls(text) == text


def test_bound_bare_urls_keeps_urls_in_code() -> None:
    inline = "use `https://example.com/path_→` as-is"
    assert bound_bare_urls(inline) == inline

    fenced = "```\nhttps://example.com/1_**x**\n```"
    assert bound_bare_urls(fenced) == fenced


def test_bound_bare_urls_keeps_mid_path_underscores() -> None:
    text = "see https://example.com/some_path/item_1 for details"
    out = bound_bare_urls(text)
    assert (
        "[https://example.com/some_path/item_1](https://example.com/some_path/item_1)"
    ) in out


def test_format_text_for_slack_converts_bounded_urls_to_mrkdwn() -> None:
    text = "bug https://github.com/o/r/issues/1985_→ done"
    out = format_text_for_slack(text)
    assert (
        "<https://github.com/o/r/issues/1985|https://github.com/o/r/issues/1985>" in out
    )
    assert "_→ done" in out
