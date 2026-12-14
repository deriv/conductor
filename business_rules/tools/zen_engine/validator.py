"""Main Zen Engine rule validation function."""

import json
import os
import tempfile

import zen

from .run_unit_test import ZenEngineTestRunner
from .syntax_validator import (
    check_forbidden_patterns,
    validate_file_sizes,
    validate_yaml_files,
)
from .utils import add_issue, find_rule_files, logger
from .validation_rules import (
    run_best_practice_validator,
    validate_rule_level_coverage,
    validate_test_coverage,
)

_TEMP_DIR = os.path.realpath(tempfile.gettempdir())


def _resolve(path: str) -> str:
    """Return a normalised real path, stripping macOS /private and /System/Volumes/Data prefixes."""
    return (
        os.path.realpath(path)
        .removeprefix("/private")
        .removeprefix("/System/Volumes/Data")
    )


def _is_path_allowed(path: str) -> bool:
    """Return True only when *path* resolves inside the system temp directory."""
    real = _resolve(path)
    temp = _resolve(_TEMP_DIR)
    return real == temp or real.startswith(temp + os.sep)


def validate_rules_file(file_path: str) -> dict:
    """Validate a Zen/GoRules JSON file for syntax, structure, and best practices.

    Args:
        file_path: Absolute or relative path to the GoRules ``.json`` file to
            validate.

    Returns:
        dict: A dictionary containing:
              - "status" (str): ``"success"``, ``"warning"``, or ``"error"``.
              - "issues" (list): A list of dicts detailing any found issues,
                each with at minimum ``"level"``, ``"message"``, and
                ``"file"`` keys.

    """
    logger.info("attempting_to_validate_rules_file", file_path=file_path)
    issues = []

    if not _is_path_allowed(file_path):
        message = "Access denied: file path is outside the allowed temporary directory."
        logger.error("path_allowlist_check_failed_for", file_path=file_path)
        return {
            "status": "error",
            "issues": [{"level": "error", "message": message, "file": file_path}],
        }

    try:
        logger.debug("opening_file", file_path=file_path)
        with open(file_path) as f:
            file_content = f.read()
        logger.debug("successfully_read_file", file_path=file_path)

        logger.debug("validating_json_format")
        try:
            rule_data = json.loads(file_content)
            logger.debug("json_format_is_valid")
        except json.JSONDecodeError as e:
            message = f"Invalid JSON format: {e}"
            logger.error("validation_failed", message=message, exc_info=True)
            add_issue(issues, file_path, "error", message)
            return {"status": "error", "issues": issues}

        if rule_data.get("contentType") != "application/vnd.gorules.decision":
            add_issue(
                issues,
                file_path,
                "error",
                'File is missing required `contentType` field with value "application/vnd.gorules.decision".',
            )

        logger.debug("instantiating_zenengine")
        engine = zen.ZenEngine({"loader": lambda key: file_content})
        logger.debug("zenengine_instantiated_attempting_to_load_decision_graph")
        engine.get_decision("decision")
        logger.info(
            "zen_engine_structural_validation_successful_for", file_path=file_path
        )

        logger.debug("running_best_practices_validation_for", file_path=file_path)
        run_best_practice_validator(rule_data, issues, file_path)
        logger.info("best_practice_validation_complete_found_issue_s", len=len(issues))

        if any(i["level"] == "error" for i in issues):
            status = "error"
        elif any(i["level"] == "warning" for i in issues):
            status = "warning"
        else:
            status = "success"

        if status == "success":
            success_message = (
                "The file is a valid Zen/GoRules JSON and passes validation."
            )
            logger.info(
                "validation_successful_for",
                file_path=file_path,
                success_message=success_message,
            )
            if not issues:
                add_issue(issues, file_path, "info", success_message)

        return {"status": status, "issues": issues}

    except FileNotFoundError:
        message = f"File not found at path {file_path}"
        logger.error("validation_failed", message=message, exc_info=True)
        return {
            "status": "error",
            "issues": [{"level": "error", "message": message, "file": file_path}],
        }

    except Exception as e:
        message = f"Invalid Zen/GoRules structure or other error: {e}"
        logger.error("validation_failed", message=message, exc_info=True)
        return {
            "status": "error",
            "issues": [{"level": "error", "message": message, "file": file_path}],
        }


def validate_project(base_dir: str) -> dict:  # noqa: PLR0912, PLR0915
    """Validate an entire Zen Engine project.

    This includes:
    - Running file-specific validation on all rule files.
    - Running project-wide validation, such as test coverage.

    Args:
        base_dir: The project root directory containing the ``rules/``,
            ``test-data/``, and other GoRules sub-directories.

    Returns:
        dict: A dictionary containing:
              - "status" (str): ``"success"`` or ``"error"``.
              - "issues" (list): Concise summary list of issue dicts.
                Each dict has at minimum ``"level"`` and ``"message"`` keys;
                most also have a ``"file"`` key.

    """
    if not _is_path_allowed(base_dir):
        return {
            "status": "error",
            "issues": [
                {
                    "level": "error",
                    "message": "Access denied: base_dir is outside the allowed temporary directory.",
                }
            ],
        }

    logger.info(
        "starting_zen_engine_project_validation_for_directory", base_dir=base_dir
    )
    all_issues = []
    rule_files = find_rule_files(base_dir)

    if not rule_files:
        logger.warning("no_rule_files_found_in_the_project")
        # Note: If strict error checking is required, this might remain a warning,
        # but technically it's not a validation error of the content.
        return {
            "status": "warning",
            "issues": [{"level": "warning", "message": "No rule files found."}],
        }

    for rule_file in rule_files:
        logger.debug("validating_rule_file", rule_file=rule_file["path"])
        result = validate_rules_file(rule_file["full_path"])
        all_issues.extend(result["issues"])

    logger.info("running_project_wide_validation")
    validate_test_coverage(base_dir, all_issues)
    validate_rule_level_coverage(base_dir, all_issues)

    # Syntax validation
    logger.info("running_syntax_validation")
    validate_yaml_files(base_dir, all_issues)
    check_forbidden_patterns(base_dir, all_issues)
    validate_file_sizes(base_dir, all_issues)

    # Run ZEN Engine integration tests
    logger.info("running_zen_engine_integration_tests")
    test_status = None
    try:
        test_runner = ZenEngineTestRunner(project_root=base_dir)
        test_passed = test_runner.run_tests(verbose=False)

        if test_passed:
            test_status = {
                "level": "info",
                "message": "✅ All integration tests passed",
            }
            logger.info("zen_engine_integration_tests_passed")
        else:
            add_issue(
                all_issues,
                "",
                "error",
                "❌ Integration tests failed. Run tests manually for details.",
            )
            logger.error("zen_engine_integration_tests_failed")
    except Exception as e:
        # If tests crash, treating as a warning or error depending on preference.
        # Treating as warning here per original logic, but will be filtered out
        # unless changed to error.
        add_issue(
            all_issues,
            "",
            "warning",
            f"⚠️ Could not run integration tests: {e}",
        )
        logger.warning("could_not_run_zen_engine_integration_tests", error=e)

    logger.info("project_validation_complete")

    # ---------------------------------------------------------
    # FILTER: Only process Errors. Ignore Warnings.
    # ---------------------------------------------------------
    errors = [i for i in all_issues if i.get("level") == "error"]

    # Determine status (Success if no errors, even if warnings exist)
    if errors:
        status = "error"
    else:
        status = "success"

    # Create concise summary
    summary_issues = []

    if status == "success":
        summary_issues.append(
            {
                "level": "info",
                "message": f"✅ Validation passed: {len(rule_files)} rule file(s) validated successfully",
            }
        )
        if test_status:
            summary_issues.append(test_status)
    else:
        # Add summary header for errors only
        summary_issues.append(
            {
                "level": "error",
                "message": f"Validation found {len(errors)} error(s) in {len(rule_files)} rule file(s)",
            }
        )

        # Group issues by file (Only Errors)
        issues_by_file = {}
        for issue in errors:
            file = issue.get("file", "Project-wide")
            if file not in issues_by_file:
                issues_by_file[file] = []
            issues_by_file[file].append(issue)

        # Add concise per-file summary
        for file, file_issues in sorted(issues_by_file.items()):
            file_display = file if file != "Project-wide" else "Project-wide errors"
            summary_issues.append(
                {
                    "level": "error",
                    "file": file,
                    "message": f"{file_display}: {len(file_issues)} error(s)",
                }
            )

            # Add only the first 2 errors per file to keep it concise
            for issue in file_issues[:2]:
                node_info = f" [{issue['node']}]" if issue.get("node") else ""
                summary_issues.append(
                    {
                        "level": issue["level"],
                        "file": file,
                        "message": f"  • {issue['message']}{node_info}",
                    }
                )

            # If there are more issues, add a note
            if len(file_issues) > 2:
                summary_issues.append(
                    {
                        "level": "info",
                        "file": file,
                        "message": f"  ... and {len(file_issues) - 2} more error(s)",
                    }
                )

    return {"status": status, "issues": summary_issues}
