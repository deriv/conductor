"""Syntax validation functions for Zen Engine projects."""

import os
import re

import yaml

from .utils import add_issue, find_files, logger

FORBIDDEN_PATTERNS = [
    "password\\s*[:=]",
    "secret\\s*[:=]",
    "token\\s*[:=]",
    "api_key\\s*[:=]",
    "private_key\\s*[:=]",
    "bearer\\s+[a-zA-Z0-9_-]{20,}",
    "sk-[a-zA-Z0-9]{20,}",
]
MAX_FILE_SIZE_MB = 5
MAX_FILE_SIZE_BYTES = MAX_FILE_SIZE_MB * 1024 * 1024


def validate_yaml_files(base_dir: str, issues: list) -> None:
    """Validate all YAML files in the project.

    Args:
        base_dir: The root directory to search for YAML files.
        issues: Mutable list to append validation issue dicts to.

    Returns:
        None. Results are appended to the ``issues`` list in place.

    """
    logger.info("validating_yaml_files")
    yaml_files = find_files(base_dir, [".yaml", ".yml"])

    if not yaml_files:
        logger.info("no_yaml_files_found_to_validate")
        return

    passed_count = 0
    for file_info in yaml_files:
        file_path = os.path.join(base_dir, file_info["path"])
        try:
            with open(file_path) as f:
                yaml.safe_load(f)
            logger.debug("valid_yaml", file_path=file_path)
            passed_count += 1
        except (yaml.YAMLError, FileNotFoundError) as e:
            message = f"Invalid YAML format: {e}"
            logger.error(
                "validation_failed_for",
                file_path=file_path,
                message=message,
                exc_info=True,
            )
            add_issue(issues, file_path, "error", message)

    logger.info(
        "yaml_validation_summary_passed_files",
        passed_count=passed_count,
        len=len(yaml_files),
    )
    if passed_count == len(yaml_files):
        logger.info("all_yaml_files_are_valid")


def check_forbidden_patterns(base_dir: str, issues: list) -> None:
    """Check for forbidden patterns in rule files.

    Scans all JSON rule files under ``base_dir`` for secrets or other
    disallowed content patterns (e.g. hardcoded tokens or passwords).

    Args:
        base_dir: The root directory to search for JSON rule files.
        issues: Mutable list to append validation issue dicts to.

    Returns:
        None. Results are appended to the ``issues`` list in place.

    """
    logger.info("checking_for_forbidden_patterns_in_rule_files")
    rule_files = find_files(base_dir, [".json"])

    if not rule_files:
        logger.info("no_rule_files_found_to_check")
        return

    for file_info in rule_files:
        file_path = os.path.join(base_dir, file_info["path"])
        try:
            with open(file_path) as f:
                content = f.read()

            for line in content.splitlines():
                # If the line contains the _description field (with quotes), ignore it.
                if '"_description"' in line:
                    continue

                # Normalize JSON-style quoted keys like:  "secret":  -> secret:
                # This makes original patterns such as `secret\s*[:=]` match correctly.
                normalized_line = re.sub(r'"([^"]+)"\s*:', r"\1:", line)

                for pattern in FORBIDDEN_PATTERNS:
                    if re.search(pattern, normalized_line, re.IGNORECASE):
                        message = f"Forbidden pattern '{pattern}' found."
                        add_issue(issues, file_path, "error", message)
        except FileNotFoundError:
            logger.error(
                "file_not_found_during_pattern_check",
                file_path=file_path,
                exc_info=True,
            )

    logger.info("forbidden_pattern_check_complete")


def validate_file_sizes(base_dir: str, issues: list) -> None:
    """Validate file sizes to ensure they are within limits.

    Checks all JSON rule files under ``base_dir`` and flags any that exceed
    ``MAX_FILE_SIZE_BYTES`` (default 5 MB).

    Args:
        base_dir: The root directory to search for JSON rule files.
        issues: Mutable list to append validation issue dicts to.

    Returns:
        None. Results are appended to the ``issues`` list in place.

    """
    logger.info("checking_file_sizes")
    rule_files = find_files(base_dir, [".json"])

    if not rule_files:
        logger.info("no_rule_files_found_to_check")
        return

    for file_info in rule_files:
        file_path = os.path.join(base_dir, file_info["path"])
        try:
            size = os.path.getsize(file_path)
            if size > MAX_FILE_SIZE_BYTES:
                size_mb = size / (1024 * 1024)
                message = (
                    f"File exceeds {MAX_FILE_SIZE_MB}MB limit (size: {size_mb:.2f}MB)."
                )
                add_issue(issues, file_path, "error", message)
        except FileNotFoundError:
            logger.error(
                "file_not_found_during_size_check", file_path=file_path, exc_info=True
            )

    logger.info("file_size_validation_complete")
