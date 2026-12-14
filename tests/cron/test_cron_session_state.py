"""Every cron run seeds the unattended flag into session state.

Without this flag the bughunt agent stops to ask a human to approve Slack posts.
"""

from __future__ import annotations

from src.cost.attribution import COST_ATTRIBUTION_STATE_KEY
from src.cron.runner import UNATTENDED_STATE_KEY, _cron_session_state


def test_every_cron_run_is_marked_unattended() -> None:
    assert _cron_session_state() == {
        UNATTENDED_STATE_KEY: "true",
        COST_ATTRIBUTION_STATE_KEY: {
            "cost_source": "cron",
            "entrypoint": "cron",
        },
    }


if __name__ == "__main__":
    test_every_cron_run_is_marked_unattended()
    print("ok")
