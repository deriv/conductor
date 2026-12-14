"""A tool for validating BuildShip JSON files using bs-node-test-suite."""

import json
import os
import re
import shutil
import tempfile

from src.logging import get_logger
from src.utils.routed_command import (
    run_routed_tmp_command_blocking as run_routed_tmp_command,
)

logger = get_logger(__name__)

_TEMP_DIR = os.path.realpath(tempfile.gettempdir())


def _is_path_allowed(path: str) -> bool:
    """Return True only when *path* resolves inside the system temp directory."""
    real = (
        os.path.realpath(str(path))
        .removeprefix("/private")
        .removeprefix("/System/Volumes/Data")
    )
    temp = (
        os.path.realpath(_TEMP_DIR)
        .removeprefix("/private")
        .removeprefix("/System/Volumes/Data")
    )
    return real == temp or real.startswith(temp + os.sep)


def _check_file_validity(file_path: str) -> dict | None:
    """Check if file exists and is a valid JSON file.

    Args:
        file_path: Absolute or relative path to the file to validate.

    Returns:
        ``None`` if the file exists, has a ``.json`` extension, and contains
        valid JSON.  Otherwise returns an error result dict with keys
        ``"status"`` (``"error"``), ``"issues"`` (list), and ``"output"``
        (str).

    """
    if not _is_path_allowed(file_path):
        message = "Access denied: file path is outside the allowed temporary directory."
        logger.error("path_allowlist_check_failed_for", file_path=file_path)
        return {
            "status": "error",
            "issues": [{"level": "error", "message": message, "file": file_path}],
            "output": "",
        }

    if not os.path.exists(file_path):
        message = f"File not found at path: {file_path}"
        logger.error("buildship_error", message=message)
        return {
            "status": "error",
            "issues": [{"level": "error", "message": message, "file": file_path}],
            "output": "",
        }

    if not file_path.endswith(".json"):
        message = f"File is not a JSON file: {file_path}"
        logger.warning("buildship_warning", message=message)
        return {
            "status": "error",
            "issues": [{"level": "error", "message": message, "file": file_path}],
            "output": "",
        }

    try:
        with open(file_path) as f:
            json.load(f)
        logger.debug("json_format_is_valid_for", file_path=file_path)
    except json.JSONDecodeError as e:
        message = f"Invalid JSON format: {e}"
        logger.error("validation_failed", message=message, exc_info=True)
        return {
            "status": "error",
            "issues": [{"level": "error", "message": message, "file": file_path}],
            "output": "",
        }
    return None


def _parse_validation_output(
    output: str, returncode: int, file_path: str
) -> tuple[str, list]:
    """Parse validation output and return status and issues.

    Args:
        output: Combined stdout/stderr text from the validation process.
        returncode: Exit code of the validation process (0 = success).
        file_path: Path to the validated file (used in issue records).

    Returns:
        Tuple of:
            status (str): ``"success"``, ``"warning"``, or ``"error"``.
            issues (list[dict]): List of issue dicts, each with ``"level"``,
                ``"message"``, and ``"file"`` keys.

    """
    issues = []

    if returncode == 0:
        if "No test files found" in output:
            message = f"No test files found for {file_path}. The file may not be a valid BuildShip node/workflow file."
            logger.warning("buildship_warning", message=message)
            issues.append({"level": "warning", "message": message, "file": file_path})
            return "warning", issues

        if "All tests passed" in output or "✓" in output:
            message = f"BuildShip file validation successful for {file_path}"
            logger.info("buildship_info", message=message)
            issues.append({"level": "info", "message": message, "file": file_path})
        return "success", issues

    # Handle error case
    error_lines = [
        line
        for line in output.split("\n")
        if "error" in line.lower() or "failed" in line.lower()
    ]
    if error_lines:
        for error_line in error_lines:
            issues.append(
                {"level": "error", "message": error_line.strip(), "file": file_path}
            )
    else:
        issues.append(
            {
                "level": "error",
                "message": f"Validation failed: {output}",
                "file": file_path,
            }
        )
    return "error", issues


def validate_json_quote_escaping(file_path: str) -> dict:
    r"""Validate that JSON files don't contain problematic escaped quotes in descriptions.

    This checks for escaped double quotes (\") inside description fields which cause
    JSON parsing errors in BuildShip workflows.

    Args:
        file_path: Path to JSON file or directory to validate.

    Returns:
        dict: A dictionary containing:
              - "status" (str): "success", "warning", or "error"
              - "issues" (list): List of found quote escaping issues
              - "output" (str): Summary message
              - "files_checked" (int): Number of files checked

    """
    logger.info("validating_json_quote_escaping_for", file_path=file_path)

    if not _is_path_allowed(file_path):
        return {
            "status": "error",
            "issues": [
                {
                    "level": "error",
                    "message": "Access denied: file path is outside the allowed temporary directory.",
                }
            ],
            "output": "",
            "files_checked": 0,
        }

    files_to_check = []

    # Determine if path is file or directory
    if os.path.isfile(file_path):
        if file_path.endswith(".json"):
            files_to_check = [file_path]
    elif os.path.isdir(file_path):
        # Recursively find all JSON files
        for root, _, files in os.walk(file_path):
            for file in files:
                if file.endswith(".json"):
                    files_to_check.append(os.path.join(root, file))
    else:
        return {
            "status": "error",
            "issues": [{"level": "error", "message": f"Path not found: {file_path}"}],
            "output": "",
            "files_checked": 0,
        }

    if not files_to_check:
        return {
            "status": "warning",
            "issues": [{"level": "warning", "message": "No JSON files found to check"}],
            "output": "No JSON files found",
            "files_checked": 0,
        }

    issues = []
    files_with_issues = []

    # Pattern to find escaped quotes in description fields
    # Matches: "description": "...\"..."
    escaped_quote_pattern = re.compile(r'"description"\s*:\s*"[^"]*\\"[^"]*"')

    for json_file in files_to_check:
        try:
            with open(json_file, encoding="utf-8") as f:
                content = f.read()

            # Find all matches
            matches = escaped_quote_pattern.findall(content)

            if matches:
                files_with_issues.append(json_file)
                for match in matches:
                    # Extract the problematic description
                    desc_match = re.search(r'"description"\s*:\s*"([^"]*)"', match)
                    if desc_match:
                        problematic_text = desc_match.group(1)

                        issues.append(
                            {
                                "level": "error",
                                "message": f"Escaped quotes found in description: {problematic_text[:50]}...",
                                "file": json_file,
                                "fix": "Replace escaped quotes with backticks for UI elements, angle brackets for placeholders, or single quotes for code examples",
                                "example": 'Change "Add variable" to `Add variable`',
                            }
                        )

        except json.JSONDecodeError:
            # Skip files with invalid JSON - other validators will catch this
            continue
        except Exception as e:
            logger.warning("error_checking", json_file=json_file, error=e)
            continue

    # Build output message
    if issues:
        output_lines = [
            "⚠️ JSON Quote Escaping Issues Found!",
            f"Found {len(issues)} issue(s) in {len(files_with_issues)} file(s)",
            "",
            "These escaped quotes cause JSON parsing errors in BuildShip.",
            "",
            "Fix by replacing with:",
            "  - Backticks ` ` for UI elements: `Add variable`, `Set Variable`",
            "  - Angle brackets < > for placeholders: <api-key>, <client-id>",
            "  - Single quotes ' ' for code: 'const x = 5'",
            "",
            "Files with issues:",
        ]
        for file in files_with_issues:
            output_lines.append(f"  - {file}")

        output = "\n".join(output_lines)
        status = "error"

        logger.error("found_quote_escaping_issues", len=len(issues))
    else:
        output = f"✅ No quote escaping issues found in {len(files_to_check)} file(s)"
        status = "success"
        logger.info("buildship_output", output=output)

    return {
        "status": status,
        "issues": issues,
        "output": output,
        "files_checked": len(files_to_check),
    }


def validate_buildship_file(file_path: str) -> dict:
    """Validate a single BuildShip JSON file.

    Args:
        file_path: Path to the BuildShip JSON file to validate.

    Returns:
        dict: A dictionary containing:
              - "status" (str): "success", "warning", or "error"
              - "issues" (list): A list of dictionaries detailing any found issues.
              - "output" (str): Raw output from the validation command.

    """
    logger.info("attempting_to_validate_buildship_file", file_path=file_path)

    # Check file validity
    error_result = _check_file_validity(file_path)
    if error_result:
        return error_result

    # Get the directory containing the file
    file_dir = os.path.dirname(os.path.abspath(file_path))

    # Run bs-node-test-suite on the directory
    try:
        logger.info("running_bs_node_test_suite_on_directory", file_dir=file_dir)
        bs_node_cmd = shutil.which("bs-node-test-suite") or "bs-node-test-suite"
        result = run_routed_tmp_command([bs_node_cmd, file_dir])

        if result.returncode == 127:
            message = (
                "bs-node-test-suite command not found. Please ensure it is installed."
            )
            logger.error("buildship_error", message=message)
            return {
                "status": "error",
                "issues": [{"level": "error", "message": message, "file": file_path}],
                "output": "",
            }

        output = result.combined
        logger.debug("bs_node_test_suite_output", output=output)

        status, issues = _parse_validation_output(output, result.returncode, file_path)
        return {"status": status, "issues": issues, "output": output}
    except Exception as e:
        message = f"Unexpected error during validation: {e}"
        logger.error(message, exc_info=True)
        return {
            "status": "error",
            "issues": [{"level": "error", "message": message, "file": file_path}],
            "output": "",
        }


def _check_directory_validity(directory_path: str) -> dict | None:
    """Check if directory exists and is valid.

    Args:
        directory_path: Path to the directory to validate.

    Returns:
        ``None`` if the path exists and is a directory.  Otherwise returns
        an error result dict with keys ``"status"`` (``"error"``),
        ``"issues"`` (list), ``"output"`` (str), and
        ``"files_validated"`` (int).

    """
    if not os.path.exists(directory_path):
        message = f"Directory not found: {directory_path}"
        logger.error("buildship_error", message=message)
        return {
            "status": "error",
            "issues": [{"level": "error", "message": message}],
            "output": "",
            "files_validated": 0,
        }

    if not os.path.isdir(directory_path):
        message = f"Path is not a directory: {directory_path}"
        logger.error("buildship_error", message=message)
        return {
            "status": "error",
            "issues": [{"level": "error", "message": message}],
            "output": "",
            "files_validated": 0,
        }
    return None


def _count_files_from_output(output: str) -> int:
    """Count total files from validation output.

    Scans stdout/stderr for lines matching the patterns
    ``"Found N JSON test file(s)"`` and ``"Found N TypeScript test file(s)"``
    and returns their sum.

    Args:
        output: Combined stdout/stderr text from the validation process.

    Returns:
        Total count of JSON and TypeScript test files reported in the output.
        Returns 0 when no matching lines are found or parsing fails.

    """
    json_files_count = 0
    ts_files_count = 0

    for line in output.split("\n"):
        if "Found" in line and "JSON test file(s)" in line:
            try:
                json_files_count = int(line.split("Found")[1].split("JSON")[0].strip())
            except (ValueError, IndexError):
                pass
        elif "Found" in line and "TypeScript test file(s)" in line:
            try:
                ts_files_count = int(
                    line.split("Found")[1].split("TypeScript")[0].strip()
                )
            except (ValueError, IndexError):
                pass

    return json_files_count + ts_files_count


def _parse_directory_validation_output(
    output: str, returncode: int, directory_path: str, total_files: int
) -> tuple[str, list]:
    """Parse directory validation output and return status and issues.

    Args:
        output: Combined stdout/stderr text from the validation process.
        returncode: Exit code of the validation process (0 = success).
        directory_path: Path to the validated directory (used in issue
            records).
        total_files: Number of files detected in the output (used in the
            success message).

    Returns:
        Tuple of:
            status (str): ``"success"``, ``"warning"``, or ``"error"``.
            issues (list[dict]): List of issue dicts, each with ``"level"``
                and ``"message"`` keys.

    """
    issues = []

    if returncode == 0:
        if "No test files found" in output:
            message = f"No BuildShip test files found in {directory_path}"
            logger.warning("buildship_warning", message=message)
            issues.append({"level": "warning", "message": message})
            return "warning", issues

        if "All tests passed" in output or total_files > 0:
            message = f"BuildShip directory validation successful. Validated {total_files} file(s)."
            logger.info("buildship_info", message=message)
            issues.append({"level": "info", "message": message})
        return "success", issues

    # Handle error case
    error_lines = [
        line
        for line in output.split("\n")
        if "error" in line.lower() or "failed" in line.lower()
    ]
    if error_lines:
        for error_line in error_lines:
            if error_line.strip():
                issues.append({"level": "error", "message": error_line.strip()})
    else:
        issues.append({"level": "error", "message": f"Validation failed: {output}"})
    return "error", issues


def _run_validation_command(command: list, directory_path: str, tool_name: str) -> dict:
    """Helper to run a validation command and parse its output loosely.

    Args:
        command: Command list to execute (e.g.
            ``["npx", "bs-node-test-suite", "."]``).
        directory_path: Working directory in which the command is run.
        tool_name: Human-readable name of the tool (used in output
            section headers and log messages).

    Returns:
        Dict with keys:
            status (str): ``"success"``, ``"warning"``, or ``"error"``.
            issues (list[dict]): List of issue dicts.
            output (str): Formatted combined stdout/stderr.
            files_validated (int): Number of files detected in the output.

    """
    try:
        logger.info(
            "running_on_directory", tool_name=tool_name, directory_path=directory_path
        )
        # Resolve full path for first command element if it's a command name
        if command and not os.path.isabs(command[0]):
            full_path_cmd = shutil.which(command[0])
            if full_path_cmd:
                command = [full_path_cmd] + command[1:]
        result = run_routed_tmp_command(command, working_directory=directory_path)

        if result.returncode == 127:
            message = f"{command[0]} command not found. Please ensure it is installed."
            logger.error("buildship_error", message=message)
            return {
                "status": "error",
                "issues": [{"level": "error", "message": message}],
                "output": f"--- {tool_name} Error ---\n{message}\n",
                "files_validated": 0,
            }

        output = result.combined
        logger.debug("output", tool_name=tool_name, output=output)

        # Attempt to count files if the tool uses standard output format
        total_files = _count_files_from_output(output)

        # Use existing parser logic
        status, issues = _parse_directory_validation_output(
            output, result.returncode, directory_path, total_files
        )

        return {
            "status": status,
            "issues": issues,
            "output": f"--- {tool_name} Output ---\n{output}\n",
            "files_validated": total_files,
        }

    except Exception as e:
        message = f"Unexpected error during {tool_name} validation: {e}"
        logger.error(message, exc_info=True)
        return {
            "status": "error",
            "issues": [{"level": "error", "message": message}],
            "output": f"--- {tool_name} Exception ---\n{message}\n",
            "files_validated": 0,
        }


def validate_buildship_directory(directory_path: str) -> dict:
    """Validate BuildShip JSON files using both bs-node-test-suite and git-manager.

    Args:
        directory_path: Path to the directory containing BuildShip JSON files.

    Returns:
        dict: A dictionary containing:
              - "status" (str): "success", "warning", or "error"
              - "issues" (list): A list of dictionaries detailing any found issues.
              - "output" (str): Combined raw output from validation commands.
              - "files_validated" (int): Estimated number of files validated.

    """
    logger.info(
        "starting_combined_buildship_directory_validation_for",
        directory_path=directory_path,
    )

    # Check directory validity
    error_result = _check_directory_validity(directory_path)
    if error_result:
        return error_result

    # Initialize results
    combined_status = "success"
    combined_issues = []
    combined_output = ""
    max_files_validated = 0

    # 0. Check JSON quote escaping FIRST (critical check)
    logger.info("running_json_quote_escaping_validation")
    quote_check = validate_json_quote_escaping(directory_path)
    combined_output += f"--- JSON Quote Escaping Check ---\n{quote_check['output']}\n\n"
    combined_issues.extend(quote_check["issues"])

    # Update status - quote escaping errors are critical
    if quote_check["status"] == "error":
        combined_status = "error"
        logger.error("quote_escaping_issues_found_must_be_fixed_before_deployment")

    # 1. Run bs-node-test-suite
    res_bs = _run_validation_command(
        ["bs-node-test-suite", directory_path],
        directory_path=os.path.dirname(
            directory_path
        ),  # bs-node-test-suite takes the target dir as arg
        tool_name="bs-node-test-suite",
    )

    # Update aggregates
    combined_output += res_bs["output"] + "\n"
    combined_issues.extend(res_bs["issues"])
    max_files_validated = max(max_files_validated, res_bs["files_validated"])
    if res_bs["status"] == "error":
        combined_status = "error"
    elif res_bs["status"] == "warning" and combined_status != "error":
        combined_status = "warning"

    # 2. Run git-manager
    # Note: git-manager is run via npx inside the target directory
    res_git = _run_validation_command(
        ["npx", "@buildshipapp/git-manager", "validate-workflows", ".", "true"],
        directory_path=directory_path,
        tool_name="git-manager",
    )

    # Update aggregates
    combined_output += res_git["output"] + "\n"
    combined_issues.extend(res_git["issues"])
    # We take the max of validated files to avoid double counting if both tools scan the same files
    max_files_validated = max(max_files_validated, res_git["files_validated"])

    # Update status logic: Error trumps Warning trumps Success
    if res_git["status"] == "error":
        combined_status = "error"
    elif res_git["status"] == "warning" and combined_status != "error":
        combined_status = "warning"

    return {
        "status": combined_status,
        "issues": combined_issues,
        "output": combined_output.strip(),
        "files_validated": max_files_validated,
    }


def validate_workflow_quality(workflows_directory: str) -> dict:
    """Validate workflow quality against best practices.

    This function runs comprehensive quality checks on API workflows, including:
    - Architecture compliance (v3 runtime, proper structure)
    - Schema validation (inputs/outputs)
    - Security checks (no hardcoded credentials, HTTPS usage)
    - Error handling implementation
    - Naming conventions
    - Node structure validation
    - Trigger configuration
    - API standards compliance
    - Serverless best practices (caching, timeouts, promise handling, cleanup)

    Args:
        workflows_directory: Path to the directory containing workflow folders.

    Returns:
        dict: A dictionary containing:
              - "status" (str): "success", "warning", or "error"
              - "issues" (list): A list of dictionaries detailing any found issues.
              - "output" (str): Formatted summary of all test results.
              - "files_validated" (int): Number of workflows tested.
              - "summary" (dict): Summary statistics (passed, failed, warnings).

    Example:
        result = validate_workflow_quality("./workflows")
        if result["status"] == "success":
            print(f"All {result['files_validated']} workflows passed quality checks!")
        else:
            for issue in result["issues"]:
                print(f"{issue['level']}: {issue['message']}")

    """
    logger.info(
        "starting_workflow_quality_validation_for",
        workflows_directory=workflows_directory,
    )

    # Check directory validity
    error_result = _check_directory_validity(workflows_directory)
    if error_result:
        return error_result

    try:
        # Import the workflow tester
        from .test_api_workflows import APIWorkflowTester

        # Run the tests
        tester = APIWorkflowTester(workflows_directory)
        results = tester.run_all_tests()

        if not results:
            return {
                "status": "warning",
                "issues": [
                    {"level": "warning", "message": "No workflows found to test"}
                ],
                "output": "No workflows found in the specified directory.",
                "files_validated": 0,
                "summary": {"passed": 0, "failed": 0, "warnings": 0},
            }

        # Aggregate statistics
        total_workflows = len(results)
        total_tests = sum(len(r.tests) for r in results)
        total_passed = sum(r.passed_count for r in results)
        total_failed = sum(r.failed_count for r in results)
        total_warnings = sum(r.warning_count for r in results)

        # Collect all issues
        issues = []

        # Add summary info
        issues.append(
            {
                "level": "info",
                "message": f"Tested {total_workflows} workflows with {total_tests} total checks",
            }
        )

        # Collect failures and warnings per workflow
        for result in results:
            workflow_name = result.workflow_name

            # Add failures
            failed_tests = [
                t for t in result.tests if not t.passed and t.severity == "error"
            ]
            for test in failed_tests:
                issues.append(
                    {
                        "level": "error",
                        "message": f"[{workflow_name}] {test.test_id}: {test.test_name} - {test.message}",
                        "workflow": workflow_name,
                        "test_id": test.test_id,
                        "category": test.category,
                    }
                )

            # Add warnings
            warning_tests = [
                t for t in result.tests if not t.passed and t.severity == "warning"
            ]
            for test in warning_tests:
                issues.append(
                    {
                        "level": "warning",
                        "message": f"[{workflow_name}] {test.test_id}: {test.test_name} - {test.message}",
                        "workflow": workflow_name,
                        "test_id": test.test_id,
                        "category": test.category,
                    }
                )

        # Build output summary
        output_lines = [
            "=== Workflow Quality Validation Results ===",
            f"Workflows Tested: {total_workflows}",
            f"Total Checks: {total_tests}",
            f"Passed: {total_passed}",
            f"Failed: {total_failed}",
            f"Warnings: {total_warnings}",
            f"Pass Rate: {(total_passed / total_tests * 100) if total_tests > 0 else 0:.1f}%",
            "",
        ]

        # Add per-workflow summary
        if total_failed > 0 or total_warnings > 0:
            output_lines.append("Workflows with Issues:")
            for result in results:
                if result.failed_count > 0 or result.warning_count > 0:
                    output_lines.append(
                        f"  - {result.workflow_name}: "
                        f"{result.failed_count} failures, {result.warning_count} warnings"
                    )
            output_lines.append("")

        output = "\n".join(output_lines)

        # Determine overall status
        if total_failed > 0:
            status = "error"
            logger.warning(
                "workflow_quality_validation_completed_with_failures",
                total_failed=total_failed,
            )
        elif total_warnings > 0:
            status = "warning"
            logger.info(
                "workflow_quality_validation_completed_with_warnings",
                total_warnings=total_warnings,
            )
        else:
            status = "success"
            logger.info("workflow_quality_validation_completed_successfully")

        return {
            "status": status,
            "issues": issues,
            "output": output,
            "files_validated": total_workflows,
            "summary": {
                "passed": total_passed,
                "failed": total_failed,
                "warnings": total_warnings,
                "total_tests": total_tests,
                "pass_rate": (total_passed / total_tests * 100)
                if total_tests > 0
                else 0,
            },
        }

    except ImportError as e:
        message = f"Could not import workflow tester: {e}"
        logger.error(message, exc_info=True)
        return {
            "status": "error",
            "issues": [{"level": "error", "message": message}],
            "output": f"Error: {message}",
            "files_validated": 0,
            "summary": {"passed": 0, "failed": 0, "warnings": 0},
        }
    except Exception as e:
        message = f"Unexpected error during workflow quality validation: {e}"
        logger.error(message, exc_info=True)
        return {
            "status": "error",
            "issues": [{"level": "error", "message": message}],
            "output": f"Error: {message}",
            "files_validated": 0,
            "summary": {"passed": 0, "failed": 0, "warnings": 0},
        }
