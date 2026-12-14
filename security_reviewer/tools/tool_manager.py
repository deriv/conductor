"""A module for initializing and managing security reviewer agent tools."""

import src.tools.file_system_review_strict as filesystem_tools
from code_reviewer.tools.review_instructions import read_claude_review_instructions
from code_reviewer.tools.vulnerability_checker import check_vulnerabilities
from issue_to_pr_agent.tools.read_repo_skills import (
    list_repository_skills,
    load_repository_skill,
    load_repository_skill_resource,
)
from src.logging import get_logger
from src.tools.api_security import run_garak, run_restler, run_schemathesis
from src.tools.async_offload import offload_sync_tool
from src.tools.bundles import (
    agent_utilities_bundle,
    combine_tool_bundles,
    filesystem_readonly_bundle,
    github_review_bundle,
)
from src.tools.github_review import (
    create_code_reviewer_access_validator,
    create_review_github_tools,
)
from src.tools.pentest import (
    run_nikto,
    run_nmap,
    run_nuclei,
    run_sqlmap,
    run_sslyze,
    run_testssl,
    run_wapiti,
    run_zap_scan,
)
from src.tools.security_scanners import (
    run_bandit,
    run_brakeman,
    run_bundler_audit,
    run_cargo_audit,
    run_checkov,
    run_codeql,
    run_dependency_audit,
    run_detect_secrets,
    run_dockle,
    run_find_sec_bugs,
    run_gitleaks,
    run_gosec,
    run_govulncheck,
    run_grype,
    run_hadolint,
    run_kube_score,
    run_kubesec,
    run_njsscan,
    run_npm_audit,
    run_pip_audit,
    run_scorecard,
    run_semgrep,
    run_syft,
    run_tfsec,
    run_trivy,
    run_trufflehog,
)

logger = get_logger(__name__)
github_tools = create_review_github_tools(create_code_reviewer_access_validator())


def get_agent_tools() -> list:
    """Initialize and return a list of tools for the security reviewer agent.

    Returns:
        List of tool functions covering PR access, security scanning (SAST, secrets,
        SCA, IaC, supply chain, API/AI, pentest), filesystem access, repository skills,
        review instructions, and agent utilities.

    """
    agent_tools: list = combine_tool_bundles(
        github_review_bundle(tool_namespace=github_tools),
        [
            read_claude_review_instructions,
            # Repo skill loaders hit code-executor file ops.
            offload_sync_tool(list_repository_skills),
            offload_sync_tool(load_repository_skill),
            offload_sync_tool(load_repository_skill_resource),
        ],
        filesystem_readonly_bundle(tool_namespace=filesystem_tools),
        # Legacy vulnerability checker (OSV + timeless patterns) — kept for coverage.
        [check_vulnerabilities],
        # SAST
        [
            run_semgrep,
            run_bandit,
            run_gosec,
            run_njsscan,
            run_brakeman,
            run_find_sec_bugs,
            run_codeql,
        ],
        # Secrets
        [run_gitleaks, run_trufflehog, run_detect_secrets],
        # SCA / dependencies
        [
            run_dependency_audit,
            run_trivy,
            run_grype,
            run_pip_audit,
            run_govulncheck,
            run_cargo_audit,
            run_bundler_audit,
            run_npm_audit,
        ],
        # IaC / container / cloud config
        [run_checkov, run_tfsec, run_hadolint, run_kubesec, run_kube_score, run_dockle],
        # Supply chain / posture
        [run_syft, run_scorecard],
        # API / AI security
        [run_schemathesis, run_restler, run_garak],
        # Dynamic / pentest tier (gated, disabled by default)
        [
            run_zap_scan,
            run_nuclei,
            run_nmap,
            run_testssl,
            run_sslyze,
            run_nikto,
            run_sqlmap,
            run_wapiti,
        ],
        agent_utilities_bundle(),
    )
    logger.info("security_reviewer_tools_configured_total_tools", len=len(agent_tools))
    return agent_tools
