# Quality-validator host adapter

Run owner + workers live in `your-org/quality-automation`
(`skills/quality-validator/`, `skills/quality-checks/`). This directory is
only the discovery_agent skill that clones that repo, fans out with
`spawn_quality_checks_worker`, and adds host filing / `web-discovery`.
Spawn returns immediately; `collect_quality_checks_worker` waits for the
next finished group so the parent can file it while others still run.
