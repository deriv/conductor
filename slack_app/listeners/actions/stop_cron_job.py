"""Handle the Stop Cron Job button action."""

from src.logging import get_logger

logger = get_logger(__name__)


def handle_stop_cron_job(ack, body, **kwargs) -> None:
    """Send a stop signal to the ADK cron endpoint when a user clicks Stop."""
    ack()
    from ...deps import get_deps

    actions = body.get("actions", [])
    if not actions:
        return
    job_id = actions[0].get("value", "")
    if not job_id:
        return

    deps = get_deps()
    try:
        url = f"{deps.adk_base_url.rstrip('/')}/cron/jobs/{job_id}/stop"
        response = deps.http_client.post(url)
        if response.status_code == 200:
            logger.info("stop_cron_job_stop_signal_sent_for_job_id", job_id=job_id)
        elif response.status_code == 409:
            logger.info("stop_cron_job_job_id_is_not_currently_running", job_id=job_id)
        else:
            logger.warning(
                f"stop_cron_job: unexpected status {response.status_code}"
                f" for job_id={job_id}"
            )
    except Exception as exc:
        logger.warning(
            "stop_cron_job_failed_to_call_stop_endpoint_for_job_id",
            job_id=job_id,
            error=exc,
        )
