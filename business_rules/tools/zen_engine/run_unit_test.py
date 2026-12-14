"""Python wrapper for ZEN Engine integration tests using Node.js SDK.

This module provides a Python interface to run the ZEN Engine test suite
that validates decision graphs against test cases using @gorules/zen-engine.
"""

import shutil
import sys
from pathlib import Path

from src.logging import get_logger
from src.utils.routed_command import run_routed_command_blocking as run_routed_command

logger = get_logger(__name__)

# Find full path to node executable to satisfy bandit B607
_NODE_EXECUTABLE: str = shutil.which("node") or "node"


class ZenEngineTestRunner:
    """Manages and executes ZEN Engine integration tests."""

    def __init__(self, project_root: str | None = None) -> None:
        """Initialize the test runner.

        Args:
            project_root: Path to the project root containing 'test-data' and 'rules'.
                         If None, uses the parent directory of zen_engine module.

        """
        if project_root is None:
            # Get the zen_engine directory path
            zen_engine_dir = Path(__file__).parent
            # Project root is 3 levels up: zen_engine -> tools -> business_rules -> project_root
            self.project_root = zen_engine_dir.parent.parent.parent
        else:
            self.project_root = Path(project_root)

        self.test_script_path = Path(__file__).parent / "zen_engine_test.js"

    def validate_setup(self) -> tuple[bool, list[str]]:
        """Validate that the test environment is properly set up.

        Returns:
            Tuple of (is_valid, error_messages)

        """
        errors = []

        # Check if project root exists
        if not self.project_root.is_dir():
            errors.append(f"Project root not found: {self.project_root}")
            return False, errors

        # Check if test script exists
        if not self.test_script_path.is_file():
            errors.append(f"Test script not found: {self.test_script_path}")
            return False, errors

        # Check if node_modules exists
        node_modules_path = self.project_root / "node_modules"
        if not node_modules_path.exists():
            errors.append(
                "Warning: 'node_modules' not found in project root. "
                "You may need to run 'npm install @gorules/zen-engine' before testing."
            )

        # Check if Node.js is available
        version_result = run_routed_command(
            [_NODE_EXECUTABLE, "--version"],
            working_directory=str(self.project_root),
        )
        if version_result.returncode != 0:
            errors.append(
                "Node.js executable not found. Please ensure Node.js is installed and in your PATH."
            )
            return False, errors

        return len(errors) == 0 or all("Warning" in e for e in errors), errors

    def run_tests(self, verbose: bool = True) -> bool:  # noqa: PLR0912
        """Execute the ZEN Engine integration tests.

        Args:
            verbose: If True, log detailed output during test execution.

        Returns:
            True if all tests passed, False otherwise.

        """
        logger.info("launching_zen_engine_tests_in", project_root=self.project_root)

        # Validate setup first
        is_valid, errors = self.validate_setup()
        if errors:
            for error in errors:
                if "Warning" in error:
                    logger.warning("zen_unit_test_warning", message=str(error))
                else:
                    logger.error("zen_unit_test_error", message=str(error))

        if not is_valid:
            logger.error("test_environment_validation_failed_cannot_proceed_with_tests")
            return False

        if verbose:
            logger.info("launching_zen_engine_integration_tests")
            logger.info("-" * 50)

        run_result = run_routed_command(
            [_NODE_EXECUTABLE, str(self.test_script_path)],
            working_directory=str(self.project_root),
        )
        if run_result.returncode != 0:
            if verbose:
                logger.info("-" * 50)
            logger.error(
                "test_suite_failed_with_exit_code", returncode=run_result.returncode
            )
            if run_result.combined:
                logger.error("zen_unit_test_output", output=run_result.combined)
            return False

        if verbose:
            logger.info("-" * 50)
            logger.info("test_execution_finished_successfully")
        else:
            logger.info("zen_engine_tests_completed_successfully")

        return True


def run_zen_engine_tests(project_root: str | None = None, verbose: bool = True) -> bool:
    """Run ZEN Engine integration tests.

    Args:
        project_root: Path to the project root containing 'test-data' and 'rules'.
                     If None, auto-detects from module location.
        verbose: If True, log detailed output during test execution.

    Returns:
        True if all tests passed, False otherwise.

    """
    runner = ZenEngineTestRunner(project_root)
    return runner.run_tests(verbose=verbose)


def main() -> None:
    """Command-line interface for running ZEN Engine tests.

    Reads an optional project root path from ``sys.argv[1]``, runs all ZEN
    Engine tests, and exits with code ``0`` on success or ``1`` on failure.

    Returns:
        None. Calls ``sys.exit`` with the appropriate exit code.

    """
    # Parse command line arguments
    if len(sys.argv) > 1:
        project_root = sys.argv[1]
    else:
        project_root = None

    # Run tests
    success = run_zen_engine_tests(project_root=project_root, verbose=True)

    # Exit with appropriate code
    sys.exit(0 if success else 1)


if __name__ == "__main__":
    main()
