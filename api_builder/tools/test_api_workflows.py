"""API Workflow Quality Tester
Tests API workflows against best practices and standards.
"""

import argparse
import json
import re
import sys
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from src.logging import get_logger

log = get_logger(__name__)


@dataclass
class TestResult:
    """Result of a single test."""

    test_id: str
    test_name: str
    category: str
    passed: bool
    message: str
    severity: str = "error"  # error, warning, info
    details: dict[str, Any] | None = None


@dataclass
class WorkflowTestResults:
    """Aggregated test results for a workflow."""

    workflow_id: str
    workflow_name: str
    workflow_path: str
    tests: list[TestResult] = field(default_factory=list)
    passed_count: int = 0
    failed_count: int = 0
    warning_count: int = 0

    def add_result(self, result: TestResult) -> None:
        """Add a test result and update counts.

        Args:
            result: The ``TestResult`` instance to record.

        Returns:
            None.

        """
        self.tests.append(result)
        if result.passed:
            self.passed_count += 1
        elif result.severity == "error":
            self.failed_count += 1
        elif result.severity == "warning":
            self.warning_count += 1

    @property
    def pass_rate(self) -> float:
        """Calculate pass rate.

        Returns:
            Percentage of passed tests (0.0–100.0). Returns 0.0 when there
            are no tests.

        """
        total = len(self.tests)
        return (self.passed_count / total * 100) if total > 0 else 0


class APIWorkflowTester:
    """Tester for API workflows."""

    # Valid node types
    VALID_NODE_TYPES = {
        "output",
        "set-variable",
        "call-workflow",
        "http",
        "loop",
        "while-loop",
        "switch",
        "legacy-switch",
        "script",
        "branch",
        "repeat",
        "parallel",
    }

    # Valid trigger types
    VALID_TRIGGER_TYPES = {"http-v2", "webhook", "schedule", "database"}

    # Valid HTTP status codes
    VALID_HTTP_STATUS_CODES = {
        "200",
        "201",
        "202",
        "204",
        "400",
        "401",
        "403",
        "404",
        "409",
        "422",
        "429",
        "500",
        "501",
        "502",
        "503",
        "504",
        "507",
    }

    # Standard error codes per HTTP status
    STANDARD_ERROR_CODES = {
        400: "BadRequest",
        401: "Unauthorized",
        403: "Forbidden",
        404: "NotFound",
        409: "Conflict",
        422: "UnprocessableEntity",
        429: "TooManyRequests",
        500: "InternalServerError",
        502: "BadGateway",
        503: "ServiceUnavailable",
        504: "GatewayTimeout",
        507: "InsufficientStorage",
    }

    def __init__(self, workflows_dir: str) -> None:
        self.workflows_dir = Path(workflows_dir)
        self.all_results: list[WorkflowTestResults] = []

    def run_all_tests(self) -> list[WorkflowTestResults]:
        """Run tests on all workflows in the directory.

        Returns:
            List of ``WorkflowTestResults`` — one per workflow directory
            found under ``self.workflows_dir``.  Returns an empty list if
            the directory does not exist.

        """
        if not self.workflows_dir.exists():
            log.error("workflows_directory_not_found", workflows_dir=self.workflows_dir)
            return []

        # Find all workflow directories
        workflow_dirs = [d for d in self.workflows_dir.iterdir() if d.is_dir()]

        for workflow_dir in workflow_dirs:
            try:
                log.debug("testing_workflow", name=workflow_dir.name)
                result = self.test_workflow(workflow_dir)
                self.all_results.append(result)

                # Log failed tests
                if result.failed_count > 0:
                    failed_tests = [
                        t
                        for t in result.tests
                        if not t.passed and t.severity == "error"
                    ]
                    if failed_tests:
                        log.warning(
                            "failed_tests_in", workflow_name=result.workflow_name
                        )
                        for test in failed_tests:
                            log.warning(
                                "log_event",
                                test_id=test.test_id,
                                test_name=test.test_name,
                                message=test.message,
                            )
            except Exception:
                log.error(
                    "failed_to_test_workflow", name=workflow_dir.name, exc_info=True
                )

        return self.all_results

    def test_workflow(self, workflow_dir: Path) -> WorkflowTestResults:
        """Test a single workflow.

        Args:
            workflow_dir: ``Path`` to the workflow directory containing
                ``schema.json``, ``nodes/``, and other workflow files.

        Returns:
            ``WorkflowTestResults`` populated with the results from all
            test categories.

        """
        workflow_name = workflow_dir.name
        results = WorkflowTestResults(
            workflow_id=workflow_name,
            workflow_name=workflow_name,
            workflow_path=str(workflow_dir),
        )

        # Load workflow files
        workflow_data = self._load_workflow_files(workflow_dir)

        # Run all test categories
        self._test_architecture(workflow_data, results)
        self._test_schemas(workflow_data, results)
        self._test_security(workflow_data, results)
        self._test_error_handling(workflow_data, results)
        self._test_naming_conventions(workflow_data, results)
        self._test_node_structure(workflow_data, results)
        self._test_triggers(workflow_data, results)
        self._test_api_standards(workflow_data, results)
        self._test_serverless_best_practices(workflow_data, results)

        return results

    def _load_workflow_files(self, workflow_dir: Path) -> dict[str, Any]:
        """Load all workflow-related files.

        Args:
            workflow_dir: ``Path`` to the workflow directory.

        Returns:
            Dict with keys ``"workflow_dir"``, ``"workflow"``, ``"inputs"``,
            ``"outputs"``, ``"triggers"``, ``"nodes"`` (dict of node name →
            node data), ``"schema"``, and ``"meta"``.  Missing files result
            in ``None`` values for the corresponding keys.

        """
        data: dict[str, Any] = {
            "workflow_dir": workflow_dir,
            "workflow": None,
            "inputs": None,
            "outputs": None,
            "triggers": None,
            "nodes": {},
            "schema": None,
            "meta": None,
        }

        # Load main workflow files
        for filename in [
            "schema.json",
            "meta.json",
            "inputs.json",
            "output.json",
            "triggers.json",
        ]:
            filepath = workflow_dir / filename
            if filepath.exists():
                try:
                    with open(filepath) as f:
                        key = filename.split(".")[0]
                        if key == "output":
                            key = "outputs"
                        data[key] = json.load(f)
                except Exception as e:
                    log.warning(
                        "failed_to_load_for",
                        filename=filename,
                        name=workflow_dir.name,
                        str=str(e),
                    )

        # Load workflow definition from schema.json
        if data["schema"]:
            data["workflow"] = data["schema"]

        # Load node files
        nodes_dir = workflow_dir / "nodes"
        if nodes_dir.exists():
            for node_dir in nodes_dir.iterdir():
                if node_dir.is_dir():
                    node_data = self._load_node_files(node_dir)
                    if node_data:
                        data["nodes"][node_dir.name] = node_data
        return data

    def _load_node_files(self, node_dir: Path) -> dict[str, Any] | None:
        """Load all files for a single node.

        Args:
            node_dir: ``Path`` to the node directory (under ``nodes/``).

        Returns:
            Dict with keys ``"node_dir"``, ``"inputs"``, ``"output"``,
            ``"config"``, ``"script"``, and ``"tests"``, or ``None`` if the
            directory contains no recognisable files.

        """
        node_data: dict[str, Any] = {
            "node_dir": node_dir,
            "inputs": None,
            "output": None,
            "config": None,
            "script": None,
            "tests": None,
        }

        for filename in ["inputs.json", "output.json", "config.json", "tests.json"]:
            filepath = node_dir / filename
            if filepath.exists():
                try:
                    with open(filepath) as f:
                        key = filename.split(".")[0]
                        node_data[key] = json.load(f)
                except Exception:  # nosec
                    pass

        # Load script files (check both script.* and main.* naming conventions)
        for basename in ["main", "script"]:
            for ext in [".js", ".ts"]:
                script_file = node_dir / f"{basename}{ext}"
                if script_file.exists():
                    try:
                        with open(script_file) as f:
                            node_data["script"] = f.read()
                            break  # Only break if successful
                    except Exception:  # nosec
                        pass  # Continue to next extension if this one fails
            if node_data["script"]:  # Break outer loop if script was loaded
                break

        return (
            node_data
            if any(v for k, v in node_data.items() if k != "node_dir")
            else None
        )

    def _get_workflow_nodes(self, data: dict[str, Any]) -> list[dict[str, Any]]:
        """Get nodes from loaded workflow data.

        Nodes are loaded from the file system (``nodes/`` folder) into
        ``data["nodes"]`` as a dict keyed by folder name.

        Args:
            data: Workflow data dict as returned by ``_load_workflow_files``.

        Returns:
            List of node data dicts for iteration. Returns an empty list
            when no nodes are found.

        """
        loaded_nodes = data.get("nodes", {})

        if isinstance(loaded_nodes, dict) and len(loaded_nodes) > 0:
            # Convert nodes dict to list of dicts for iteration
            # Each key is a node folder name, value is the loaded node data
            return [
                {"id": node_id, **node_data}
                if isinstance(node_data, dict)
                else {"id": node_id}
                for node_id, node_data in loaded_nodes.items()
            ]
        else:
            return []

    # ==================== TEST CATEGORIES ====================

    def _test_architecture(
        self, data: dict[str, Any], results: WorkflowTestResults
    ) -> None:
        """Test workflow architecture compliance.

        Args:
            data: Workflow data dict as returned by ``_load_workflow_files``.
            results: ``WorkflowTestResults`` instance to append test results
                to.

        Returns:
            None. Results are added to ``results`` in place.

        """
        workflow = data.get("workflow", {})

        log.debug(
            "testing_architecture_workflow_keys",
            list_if_isinstance_else_not_a_dict=list(workflow.keys())
            if isinstance(workflow, dict)
            else "not a dict",
        )
        log.debug("testing_architecture_data_keys", list=list(data.keys()))

        # Test ARCH-001: Runtime version must be 'v3'
        runtime_version = workflow.get("runtimeVersion")
        log.debug("arch_001_runtimeversion", runtime_version=runtime_version)
        results.add_result(
            TestResult(
                test_id="ARCH-001",
                test_name="Runtime Version is v3",
                category="Architecture",
                passed=runtime_version == "v3",
                message=f"Runtime version: {runtime_version}"
                if runtime_version
                else "Missing runtimeVersion",
                severity="error",
            )
        )

        # Test ARCH-002: Workflow must have id
        workflow_id = workflow.get("id")
        results.add_result(
            TestResult(
                test_id="ARCH-002",
                test_name="Workflow has ID",
                category="Architecture",
                passed=bool(workflow_id),
                message=f"Workflow ID: {workflow_id}"
                if workflow_id
                else "Missing workflow ID",
                severity="error",
            )
        )

        # Test ARCH-003: Workflow must have name
        workflow_name = workflow.get("name")
        results.add_result(
            TestResult(
                test_id="ARCH-003",
                test_name="Workflow has Name",
                category="Architecture",
                passed=bool(workflow_name),
                message=f"Workflow name: {workflow_name}"
                if workflow_name
                else "Missing workflow name",
                severity="error",
            )
        )

        # Test ARCH-004: Workflow must have nodes
        # Nodes are loaded from file system into data["nodes"] dict
        loaded_nodes = data.get("nodes", {})
        node_count = len(loaded_nodes) if isinstance(loaded_nodes, dict) else 0
        has_nodes = node_count > 0
        log.debug(
            "arch_004_loaded_nodes_count_node_names",
            node_count=node_count,
            list_if_isinstance_else_n_a=list(loaded_nodes.keys())
            if isinstance(loaded_nodes, dict)
            else "N/A",
        )

        results.add_result(
            TestResult(
                test_id="ARCH-004",
                test_name="Workflow has Nodes",
                category="Architecture",
                passed=has_nodes,
                message=f"Node count: {node_count}",
                severity="error",
            )
        )

        # Test ARCH-005: Workflow structure is valid
        # Note: Modern BuildShip workflows use implicit connections via nodeValues,
        # not explicit edges. This test just confirms the structure loaded correctly.
        loaded_nodes = data.get("nodes", {})
        node_count_loaded = len(loaded_nodes) if isinstance(loaded_nodes, dict) else 0
        results.add_result(
            TestResult(
                test_id="ARCH-005",
                test_name="Workflow Structure Valid",
                category="Architecture",
                passed=node_count_loaded > 0,
                message=f"Loaded {node_count_loaded} node script(s) from filesystem",
                severity="info",
            )
        )

    def _test_schemas(self, data: dict[str, Any], results: WorkflowTestResults) -> None:
        """Test input/output schemas.

        Args:
            data: Workflow data dict as returned by ``_load_workflow_files``.
            results: ``WorkflowTestResults`` instance to append test results to.

        Returns:
            None. Results are added to ``results`` in place.

        """
        inputs = data.get("inputs", {})
        outputs = data.get("outputs", {})

        log.debug(
            "testing_schemas_inputs_keys",
            list_if_isinstance_else_not_a_dict=list(inputs.keys())
            if isinstance(inputs, dict)
            else "not a dict",
        )
        log.debug(
            "testing_schemas_outputs_keys",
            list_if_isinstance_else_not_a_dict=list(outputs.keys())
            if isinstance(outputs, dict)
            else "not a dict",
        )

        # Test SCHEMA-001: Inputs must have schema
        input_properties = (
            inputs.get("properties", {}) if isinstance(inputs, dict) else {}
        )
        input_field_count = (
            len(input_properties) if isinstance(input_properties, dict) else 0
        )
        results.add_result(
            TestResult(
                test_id="SCHEMA-001",
                test_name="Inputs Schema Exists",
                category="Schema",
                passed=bool(inputs) and input_field_count > 0,
                message=f"Found {input_field_count} input fields"
                if input_field_count > 0
                else "Missing inputs schema",
                severity="warning",
            )
        )

        # Test SCHEMA-002: Outputs must have schema
        output_properties = (
            outputs.get("properties", {}) if isinstance(outputs, dict) else {}
        )
        output_field_count = (
            len(output_properties) if isinstance(output_properties, dict) else 0
        )
        results.add_result(
            TestResult(
                test_id="SCHEMA-002",
                test_name="Outputs Schema Exists",
                category="Schema",
                passed=bool(outputs) and output_field_count > 0,
                message=f"Found {output_field_count} output fields"
                if output_field_count > 0
                else "Missing outputs schema",
                severity="warning",
            )
        )

        # Test SCHEMA-003: Schema fields have types
        if inputs:
            # Check actual fields inside "properties" (JSON Schema structure)
            properties = (
                inputs.get("properties", {}) if isinstance(inputs, dict) else {}
            )
            log.debug(
                "schema_003_properties_keys",
                list_if_isinstance_else_not_a_dict=list(properties.keys())
                if isinstance(properties, dict)
                else "not a dict",
            )
            if isinstance(properties, dict):
                fields_without_type = [
                    k
                    for k, v in properties.items()
                    if isinstance(v, dict) and not v.get("type")
                ]
                results.add_result(
                    TestResult(
                        test_id="SCHEMA-003",
                        test_name="Input Fields Have Types",
                        category="Schema",
                        passed=len(fields_without_type) == 0,
                        message=f"Fields without type: {fields_without_type}"
                        if fields_without_type
                        else "All fields typed",
                        severity="error",
                    )
                )
            else:
                # If no properties structure, skip this test
                results.add_result(
                    TestResult(
                        test_id="SCHEMA-003",
                        test_name="Input Fields Have Types",
                        category="Schema",
                        passed=True,
                        message="No properties to validate",
                        severity="info",
                    )
                )

        # Test SCHEMA-004: Required fields are marked
        if inputs and isinstance(inputs, dict):
            required_fields = inputs.get("required", [])
            has_required = (
                isinstance(required_fields, list) and len(required_fields) > 0
            )
            results.add_result(
                TestResult(
                    test_id="SCHEMA-004",
                    test_name="Has Required Field Markers",
                    category="Schema",
                    passed=True,  # Always pass, just informational
                    message=f"Has {len(required_fields) if isinstance(required_fields, list) else 0} required fields"
                    if has_required
                    else "No required fields marked",
                    severity="info",
                )
            )

        # Test SCHEMA-005: Sensitive fields marked
        self._test_sensitive_fields(inputs, results)

    def _test_sensitive_fields(
        self, schema: dict[str, Any], results: WorkflowTestResults
    ) -> None:
        """Check if sensitive fields are properly marked.

        Args:
            schema: JSON Schema dict (inputs or outputs) to inspect for
                sensitive field names.
            results: ``WorkflowTestResults`` instance to append test results to.

        Returns:
            None. Results are added to ``results`` in place.

        """
        sensitive_keywords = {
            "password",
            "secret",
            "token",
            "key",
            "credential",
            "api_key",
            "apikey",
        }
        unmarked_sensitive = []

        for field_name, field_data in schema.items():
            if isinstance(field_data, dict):
                field_lower = field_name.lower()
                if any(keyword in field_lower for keyword in sensitive_keywords):
                    if not field_data.get("sensitive") and not field_data.get("secret"):
                        unmarked_sensitive.append(field_name)

        results.add_result(
            TestResult(
                test_id="SCHEMA-005",
                test_name="Sensitive Fields Marked",
                category="Schema",
                passed=len(unmarked_sensitive) == 0,
                message=f"Unmarked sensitive fields: {unmarked_sensitive}"
                if unmarked_sensitive
                else "All sensitive fields marked",
                severity="warning",
            )
        )

    def _test_security(
        self, data: dict[str, Any], results: WorkflowTestResults
    ) -> None:
        """Test security best practices.

        Args:
            data: Workflow data dict as returned by ``_load_workflow_files``.
            results: ``WorkflowTestResults`` instance to append test results to.

        Returns:
            None. Results are added to ``results`` in place.

        """
        # Test SEC-001: No hardcoded credentials in scripts
        has_hardcoded = False
        suspicious_patterns = [
            r'password\s*=\s*["\']',
            r'api[_-]?key\s*=\s*["\']',
            r'secret\s*=\s*["\']',
        ]

        for node_name, node_data in data.get("nodes", {}).items():
            script = node_data.get("script", "")
            if script:
                for pattern in suspicious_patterns:
                    if re.search(pattern, script, re.IGNORECASE):
                        has_hardcoded = True
                        break

        results.add_result(
            TestResult(
                test_id="SEC-001",
                test_name="No Hardcoded Credentials",
                category="Security",
                passed=not has_hardcoded,
                message="No hardcoded credentials found"
                if not has_hardcoded
                else "Found potential hardcoded credentials",
                severity="error",
            )
        )

        # Test SEC-002: HTTPS for external calls
        uses_http = False
        for node_name, node_data in data.get("nodes", {}).items():
            config = node_data.get("config", {})
            url = config.get("url", "")
            if (
                url
                and url.startswith("http://")
                and not url.startswith("http://localhost")
            ):
                uses_http = True

        results.add_result(
            TestResult(
                test_id="SEC-002",
                test_name="Uses HTTPS for External Calls",
                category="Security",
                passed=not uses_http,
                message="All external calls use HTTPS"
                if not uses_http
                else "Found HTTP (not HTTPS) calls",
                severity="warning",
            )
        )

    def _test_error_handling(
        self, data: dict[str, Any], results: WorkflowTestResults
    ) -> None:
        """Test error handling implementation.

        Args:
            data: Workflow data dict as returned by ``_load_workflow_files``.
            results: ``WorkflowTestResults`` instance to append test results to.

        Returns:
            None. Results are added to ``results`` in place.

        """
        data.get("workflow", {})
        nodes = self._get_workflow_nodes(data)

        # Test ERR-001: Has error handling nodes
        error_nodes = [
            n
            for n in nodes
            if isinstance(n, dict)
            and (
                "error" in n.get("type", "").lower()
                or "catch" in n.get("type", "").lower()
            )
        ]
        results.add_result(
            TestResult(
                test_id="ERR-001",
                test_name="Has Error Handling",
                category="Error Handling",
                passed=len(error_nodes) > 0,
                message=f"Found {len(error_nodes)} error handling nodes"
                if error_nodes
                else "No error handling nodes",
                severity="warning",
            )
        )

        # Test ERR-002: Output node has error responses
        output_nodes = [n for n in nodes if n.get("type") == "output"]
        for output_node in output_nodes:
            node_id = output_node.get("id", "").split("-")[0]
            node_data = data.get("nodes", {}).get(node_id, {})
            config = node_data.get("config", {})
            responses = config.get("responses", {})

            has_error_responses = any(
                str(status).startswith(("4", "5")) for status in responses.keys()
            )
            results.add_result(
                TestResult(
                    test_id="ERR-002",
                    test_name="Output Has Error Responses",
                    category="Error Handling",
                    passed=has_error_responses,
                    message="Output defines error responses"
                    if has_error_responses
                    else "No error responses defined",
                    severity="warning",
                )
            )

    def _test_naming_conventions(
        self, data: dict[str, Any], results: WorkflowTestResults
    ) -> None:
        """Test naming conventions.

        Args:
            data: Workflow data dict as returned by ``_load_workflow_files``.
            results: ``WorkflowTestResults`` instance to append test results to.

        Returns:
            None. Results are added to ``results`` in place.

        """
        workflow = data.get("workflow", {})
        workflow_name = workflow.get("name", "")

        # Test NAME-001: Workflow name uses kebab-case, snake_case, or HTTP method prefix pattern
        # Allow patterns like: "POST - Currencies", "GET - client acquisition", "get-something", "get_something"
        is_http_method_pattern = bool(
            re.match(
                r"^(GET|POST|PUT|DELETE|PATCH)\s+-\s+[A-Za-z0-9\s_-]+$", workflow_name
            )
        )
        is_valid_name = is_http_method_pattern

        results.add_result(
            TestResult(
                test_id="NAME-001",
                test_name="Workflow Name Convention",
                category="Naming",
                passed=is_valid_name,
                message=f"Workflow name '{workflow_name}' follows convention"
                if is_valid_name
                else f"Workflow name '{workflow_name}' should use kebab-case, snake_case, or 'HTTP_METHOD - Name' pattern",
                severity="warning",
            )
        )

        # Test NAME-002: Node names are descriptive
        nodes = self._get_workflow_nodes(data)
        short_names = [
            n.get("type")
            for n in nodes
            if isinstance(n, dict) and n.get("type") and len(n.get("type", "")) < 3
        ]
        results.add_result(
            TestResult(
                test_id="NAME-002",
                test_name="Node Names Are Descriptive",
                category="Naming",
                passed=len(short_names) == 0,
                message="All node names are descriptive"
                if not short_names
                else f"Short node names found: {short_names}",
                severity="info",
            )
        )

    def _test_node_structure(
        self, data: dict[str, Any], results: WorkflowTestResults
    ) -> None:
        """Test node structure.

        Args:
            data: Workflow data dict as returned by ``_load_workflow_files``.
            results: ``WorkflowTestResults`` instance to append test results to.

        Returns:
            None. Results are added to ``results`` in place.

        """
        # Test NODE-001: All nodes have valid types
        data.get("workflow", {})
        nodes = self._get_workflow_nodes(data)

        for node in nodes:
            if not isinstance(node, dict):
                continue
            node_type = node.get("type")
            if node_type:
                is_valid = node_type in self.VALID_NODE_TYPES
                results.add_result(
                    TestResult(
                        test_id="NODE-001",
                        test_name=f"Valid Node Type: {node_type}",
                        category="Node Structure",
                        passed=is_valid,
                        message=f"Node type '{node_type}' is valid"
                        if is_valid
                        else f"Invalid node type: {node_type}",
                        severity="error",
                    )
                )

    def _test_triggers(
        self, data: dict[str, Any], results: WorkflowTestResults
    ) -> None:
        """Test trigger configuration.

        Args:
            data: Workflow data dict as returned by ``_load_workflow_files``.
            results: ``WorkflowTestResults`` instance to append test results to.

        Returns:
            None. Results are added to ``results`` in place.

        """
        triggers = data.get("triggers", [])

        log.debug(
            "testing_triggers_triggers_type_length",
            name=type(triggers).__name__,
            len_if_isinstance_else_n_a=len(triggers)
            if isinstance(triggers, list | dict)
            else "N/A",
        )

        # Test TRIG-001: Has valid trigger type
        if triggers:
            # Handle triggers as list (array of trigger objects)
            if isinstance(triggers, list):
                for trigger in triggers:
                    if isinstance(trigger, dict):
                        trigger_type = trigger.get("type")
                        log.debug(
                            "trig_001_trigger_type_from_list", trigger_type=trigger_type
                        )
                        if trigger_type:
                            is_valid = trigger_type in self.VALID_TRIGGER_TYPES
                            results.add_result(
                                TestResult(
                                    test_id="TRIG-001",
                                    test_name="Valid Trigger Type",
                                    category="Triggers",
                                    passed=is_valid,
                                    message=f"Trigger type '{trigger_type}' is valid"
                                    if is_valid
                                    else f"Invalid trigger type: {trigger_type}",
                                    severity="error",
                                )
                            )
            # Handle triggers as dict (single trigger object - legacy format)
            elif isinstance(triggers, dict):
                trigger_type = triggers.get("type")
                log.debug("trig_001_trigger_type_from_dict", trigger_type=trigger_type)
                if trigger_type:
                    is_valid = trigger_type in self.VALID_TRIGGER_TYPES
                    results.add_result(
                        TestResult(
                            test_id="TRIG-001",
                            test_name="Valid Trigger Type",
                            category="Triggers",
                            passed=is_valid,
                            message=f"Trigger type '{trigger_type}' is valid"
                            if is_valid
                            else f"Invalid trigger type: {trigger_type}",
                            severity="error",
                        )
                    )
        else:
            results.add_result(
                TestResult(
                    test_id="TRIG-001",
                    test_name="Has Trigger",
                    category="Triggers",
                    passed=False,
                    message="No triggers defined",
                    severity="warning",
                )
            )

    def _test_api_standards(
        self, data: dict[str, Any], results: WorkflowTestResults
    ) -> None:
        """Test API standards compliance.

        Args:
            data: Workflow data dict as returned by ``_load_workflow_files``.
            results: ``WorkflowTestResults`` instance to append test results to.

        Returns:
            None. Results are added to ``results`` in place.

        """
        # Test API-001: Uses standard HTTP methods
        data.get("workflow", {})
        nodes = self._get_workflow_nodes(data)

        for node in nodes:
            if not isinstance(node, dict):
                continue
            if node.get("type") == "http":
                node_id = node.get("id", "").split("-")[0]
                node_data = data.get("nodes", {}).get(node_id, {})
                config = node_data.get("config", {})
                method = config.get("method", "").upper()

                valid_methods = {"GET", "POST", "PUT", "PATCH", "DELETE"}
                results.add_result(
                    TestResult(
                        test_id="API-001",
                        test_name=f"Valid HTTP Method: {method}",
                        category="API Standards",
                        passed=method in valid_methods,
                        message=f"HTTP method '{method}' is valid"
                        if method in valid_methods
                        else f"Invalid HTTP method: {method}",
                        severity="error",
                    )
                )

        # Test API-002: Uses standard status codes
        output_nodes = [n for n in nodes if n.get("type") == "output"]
        for output_node in output_nodes:
            node_id = output_node.get("id", "").split("-")[0]
            node_data = data.get("nodes", {}).get(node_id, {})
            config = node_data.get("config", {})
            responses = config.get("responses", {})

            for status_code in responses.keys():
                is_valid = str(status_code) in self.VALID_HTTP_STATUS_CODES
                results.add_result(
                    TestResult(
                        test_id="API-002",
                        test_name=f"Valid Status Code: {status_code}",
                        category="API Standards",
                        passed=is_valid,
                        message=f"Status code {status_code} is standard"
                        if is_valid
                        else f"Non-standard status code: {status_code}",
                        severity="warning",
                    )
                )

    def _test_serverless_best_practices(
        self, data: dict[str, Any], results: WorkflowTestResults
    ) -> None:
        """Test serverless best practices in node scripts.

        Args:
            data: Workflow data dict as returned by ``_load_workflow_files``.
            results: ``WorkflowTestResults`` instance to append test results to.

        Returns:
            None. Results are added to ``results`` in place.

        """
        nodes_data = data.get("nodes", {})

        for node_id, node_data in nodes_data.items():
            if not isinstance(node_data, dict):
                continue

            script = node_data.get("script", "")
            if not script:
                continue

            # Test PERF-001: Check for global caching pattern
            has_global_cache = self._check_global_caching(script)
            results.add_result(
                TestResult(
                    test_id="PERF-001",
                    test_name=f"Global Caching Pattern - {node_id[:8]}",
                    category="Performance & Serverless",
                    passed=has_global_cache
                    or "let "
                    not in script.lower(),  # Pass if using caching or no client initialization
                    message="Uses global caching for clients/instances"
                    if has_global_cache
                    else "Consider caching clients globally to prevent re-initialization",
                    severity="warning",
                )
            )

            # Test PERF-002: Check for timeouts in API calls
            has_timeout = self._check_api_timeouts(script)
            results.add_result(
                TestResult(
                    test_id="PERF-002",
                    test_name=f"API Call Timeouts - {node_id[:8]}",
                    category="Performance & Serverless",
                    passed=has_timeout,
                    message="API calls have timeout configuration"
                    if has_timeout
                    else "API calls should have timeouts to prevent hanging requests",
                    severity="warning",
                )
            )

            # Test PERF-003: Check for unhandled promise rejections
            unhandled_promises = self._check_unhandled_promises(script)
            if unhandled_promises:
                results.add_result(
                    TestResult(
                        test_id="PERF-003",
                        test_name=f"Unhandled Promises - {node_id[:8]}",
                        category="Performance & Serverless",
                        passed=False,
                        message=f"Found {unhandled_promises} potential unhandled promise(s). Non-awaited async calls should have .catch() handlers",
                        severity="warning",
                    )
                )
            else:
                results.add_result(
                    TestResult(
                        test_id="PERF-003",
                        test_name=f"Promise Handling - {node_id[:8]}",
                        category="Performance & Serverless",
                        passed=True,
                        message="No unhandled promises detected",
                        severity="warning",
                    )
                )

            # Test PERF-004: Check for cleanup code
            has_cleanup = self._check_cleanup_code(script)
            if not has_cleanup and ("new " in script or "connect" in script.lower()):
                results.add_result(
                    TestResult(
                        test_id="PERF-004",
                        test_name=f"Resource Cleanup - {node_id[:8]}",
                        category="Performance & Serverless",
                        passed=False,
                        message="Consider adding cleanup code to release resources (close connections, clear timeouts, etc.)",
                        severity="info",
                    )
                )

    def _check_global_caching(self, script: str) -> bool:
        """Check if script uses global caching pattern for clients.

        Args:
            script: Source code string of the node script.

        Returns:
            True if a global caching pattern (e.g. ``if (!client) { client = new … }``)
            is detected, False otherwise.

        """
        # Look for pattern: let/var someClient; ... if (!someClient) { someClient = new ... }
        import re

        # Check for global variable declarations
        re.findall(r"^\s*(let|var)\s+(\w+)\s*:", script, re.MULTILINE)

        # Check for caching pattern: if (!variable) { variable = new ... }
        cache_patterns = [
            r"if\s*\(\s*!\s*\w+\s*\)",  # if (!someClient)
            r'if\s*\(\s*typeof\s+\w+\s*===\s*[\'"]undefined[\'"]',  # if (typeof someClient === 'undefined')
            r"\|\|\s*\(.*=\s*new\s+",  # someClient || (someClient = new ...)
        ]

        for pattern in cache_patterns:
            if re.search(pattern, script):
                return True

        return False

    def _check_api_timeouts(self, script: str) -> bool:
        """Check if API calls have timeout configuration.

        Args:
            script: Source code string of the node script.

        Returns:
            True if the script contains no API calls, or if it does and a
            timeout pattern (``timeout: …``, ``AbortController``, etc.) is
            present; False if API calls are present but no timeout is found.

        """
        import re

        # Check for common timeout patterns
        timeout_patterns = [
            r"timeout\s*[:=]\s*\d+",  # timeout: 5000 or timeout = 5000
            r"setTimeout\s*\(",  # setTimeout()
            r"AbortController",  # Using AbortController for timeouts
            r"signal\s*:",  # signal: controller.signal
        ]

        # Only check if there are API calls
        has_api_calls = any(
            keyword in script for keyword in ["fetch(", "axios(", "http.", "https."]
        )

        if not has_api_calls:
            return True  # No API calls, so no timeout needed

        for pattern in timeout_patterns:
            if re.search(pattern, script):
                return True

        return False

    def _check_unhandled_promises(self, script: str) -> int:
        """Check for unhandled promise rejections.

        Args:
            script: Source code string of the node script.

        Returns:
            Count of lines that appear to make async calls without ``await``,
            ``.then()``, or ``.catch()`` handling.

        """
        import re

        # Find async function calls that are not awaited
        # Pattern: someAsyncFunc() that's not preceded by await and not followed by .then or .catch

        # Find all async function calls (functions ending with (), common async names)

        unhandled_count = 0

        # Look for async functions without await or catch
        lines = script.split("\n")
        for line in lines:
            # Skip comments
            if line.strip().startswith("//") or line.strip().startswith("*"):
                continue

            # Check if line has async call without await
            if re.search(r"(?<!await\s)\w+\s*\([^)]*\)\s*;", line):
                # Check if it's followed by .catch or .then
                if ".catch" not in line and ".then" not in line and "await" not in line:
                    # Check if it's an async-looking function
                    if any(
                        keyword in line.lower()
                        for keyword in ["async", "fetch", "axios", "promise"]
                    ):
                        unhandled_count += 1

        return unhandled_count

    def _check_cleanup_code(self, script: str) -> bool:
        """Check for cleanup code patterns.

        Args:
            script: Source code string of the node script.

        Returns:
            True if the script contains a cleanup pattern such as
            ``.close()``, ``.disconnect()``, ``clearTimeout()``, or a
            ``finally {}`` block; False otherwise.

        """
        import re

        cleanup_patterns = [
            r"\.close\s*\(",  # .close()
            r"\.disconnect\s*\(",  # .disconnect()
            r"\.destroy\s*\(",  # .destroy()
            r"clearTimeout\s*\(",  # clearTimeout()
            r"clearInterval\s*\(",  # clearInterval()
            r"finally\s*\{",  # try-finally blocks
        ]

        for pattern in cleanup_patterns:
            if re.search(pattern, script):
                return True

        return False

    # ==================== REPORT GENERATION ====================

    def generate_html_report(self, output_dir: str) -> str:
        """Generate HTML report.

        Args:
            output_dir: Directory path where the HTML report file will be
                written. Created if it does not exist.

        Returns:
            Absolute path string to the generated HTML report file.

        """
        output_path = Path(output_dir)
        output_path.mkdir(parents=True, exist_ok=True)

        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        report_file = output_path / f"api_workflow_test_report_{timestamp}.html"

        total_workflows = len(self.all_results)
        total_tests = sum(len(r.tests) for r in self.all_results)
        total_passed = sum(r.passed_count for r in self.all_results)
        total_failed = sum(r.failed_count for r in self.all_results)
        total_warnings = sum(r.warning_count for r in self.all_results)

        html_content = f"""<!DOCTYPE html>
<html lang="en">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>API Workflow Test Report</title>
    <style>
        * {{ margin: 0; padding: 0; box-sizing: border-box; }}
        body {{ font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif; background: #f5f5f5; padding: 20px; }}
        .container {{ max-width: 1200px; margin: 0 auto; background: white; border-radius: 8px; box-shadow: 0 2px 8px rgba(0,0,0,0.1); }}
        .header {{ background: linear-gradient(135deg, #667eea 0%, #764ba2 100%); color: white; padding: 30px; border-radius: 8px 8px 0 0; }}
        .header h1 {{ font-size: 28px; margin-bottom: 10px; }}
        .header .subtitle {{ opacity: 0.9; font-size: 14px; }}
        .summary {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(200px, 1fr)); gap: 20px; padding: 30px; border-bottom: 1px solid #eee; }}
        .summary-card {{ padding: 20px; border-radius: 8px; background: #f9f9f9; }}
        .summary-card .value {{ font-size: 32px; font-weight: bold; margin: 10px 0; }}
        .summary-card .label {{ color: #666; font-size: 14px; }}
        .passed {{ color: #10b981; }}
        .failed {{ color: #ef4444; }}
        .warning {{ color: #f59e0b; }}
        .workflows {{ padding: 30px; }}
        .workflow {{ margin-bottom: 30px; border: 1px solid #e5e5e5; border-radius: 8px; overflow: hidden; }}
        .workflow-header {{ background: #f9f9f9; padding: 20px; cursor: pointer; display: flex; justify-content: space-between; align-items: center; }}
        .workflow-header:hover {{ background: #f0f0f0; }}
        .workflow-header h3 {{ font-size: 18px; }}
        .workflow-stats {{ display: flex; gap: 15px; font-size: 14px; }}
        .workflow-body {{ padding: 20px; background: white; display: none; }}
        .workflow.expanded .workflow-body {{ display: block; }}
        .test {{ padding: 15px; margin-bottom: 10px; border-radius: 6px; border-left: 4px solid; }}
        .test.pass {{ background: #f0fdf4; border-color: #10b981; }}
        .test.fail {{ background: #fef2f2; border-color: #ef4444; }}
        .test.warn {{ background: #fffbeb; border-color: #f59e0b; }}
        .test-header {{ display: flex; justify-content: space-between; align-items: center; margin-bottom: 5px; }}
        .test-id {{ font-family: monospace; font-size: 12px; padding: 2px 6px; background: rgba(0,0,0,0.05); border-radius: 3px; }}
        .test-category {{ font-size: 12px; color: #666; }}
        .test-message {{ font-size: 14px; color: #333; }}
        .filter-bar {{ padding: 20px 30px; background: #f9f9f9; border-bottom: 1px solid #eee; display: flex; gap: 10px; flex-wrap: wrap; }}
        .filter-btn {{ padding: 8px 16px; border: 1px solid #ddd; background: white; border-radius: 6px; cursor: pointer; font-size: 14px; }}
        .filter-btn.active {{ background: #667eea; color: white; border-color: #667eea; }}
        .search-box {{ flex: 1; min-width: 200px; padding: 8px 16px; border: 1px solid #ddd; border-radius: 6px; font-size: 14px; }}
    </style>
</head>
<body>
    <div class="container">
        <div class="header">
            <h1>🚀 API Workflow Test Report</h1>
            <div class="subtitle">Generated: {datetime.now().strftime("%Y-%m-%d %H:%M:%S")}</div>
        </div>

        <div class="summary">
            <div class="summary-card">
                <div class="label">Total Workflows</div>
                <div class="value">{total_workflows}</div>
            </div>
            <div class="summary-card">
                <div class="label">Total Tests</div>
                <div class="value">{total_tests}</div>
            </div>
            <div class="summary-card">
                <div class="label">Passed</div>
                <div class="value passed">{total_passed}</div>
            </div>
            <div class="summary-card">
                <div class="label">Failed</div>
                <div class="value failed">{total_failed}</div>
            </div>
            <div class="summary-card">
                <div class="label">Warnings</div>
                <div class="value warning">{total_warnings}</div>
            </div>
            <div class="summary-card">
                <div class="label">Pass Rate</div>
                <div class="value passed">{(total_passed / total_tests * 100) if total_tests > 0 else 0:.1f}%</div>
            </div>
        </div>

        <div class="filter-bar">
            <input type="text" class="search-box" id="searchBox" placeholder="Search workflows...">
            <button class="filter-btn active" onclick="filterTests('all')">All</button>
            <button class="filter-btn" onclick="filterTests('failed')">Failed Only</button>
            <button class="filter-btn" onclick="filterTests('passed')">Passed Only</button>
            <button class="filter-btn" onclick="filterTests('warnings')">Warnings Only</button>
        </div>

        <div class="workflows" id="workflows">
"""

        for result in self.all_results:
            status_emoji = "✅" if result.failed_count == 0 else "❌"
            html_content += f"""
            <div class="workflow" data-workflow-name="{result.workflow_name.lower()}">
                <div class="workflow-header" onclick="this.parentElement.classList.toggle('expanded')">
                    <h3>{status_emoji} {result.workflow_name}</h3>
                    <div class="workflow-stats">
                        <span class="passed">✓ {result.passed_count}</span>
                        <span class="failed">✗ {result.failed_count}</span>
                        <span class="warning">⚠ {result.warning_count}</span>
                        <span>({result.pass_rate:.1f}%)</span>
                    </div>
                </div>
                <div class="workflow-body">
"""
            for test in result.tests:
                test_class = (
                    "pass"
                    if test.passed
                    else ("warn" if test.severity == "warning" else "fail")
                )
                test_icon = (
                    "✓" if test.passed else ("⚠" if test.severity == "warning" else "✗")
                )
                html_content += f"""
                    <div class="test {test_class}" data-severity="{test.severity}">
                        <div class="test-header">
                            <span><strong>{test_icon} {test.test_name}</strong> <span class="test-id">{test.test_id}</span></span>
                            <span class="test-category">{test.category}</span>
                        </div>
                        <div class="test-message">{test.message}</div>
                    </div>
"""
            html_content += """
                </div>
            </div>
"""

        html_content += """
        </div>
    </div>
    <script>
        function filterTests(type) {
            const workflows = document.querySelectorAll('.workflow');
            document.querySelectorAll('.filter-btn').forEach(btn => btn.classList.remove('active'));
            event.target.classList.add('active');

            workflows.forEach(workflow => {
                const tests = workflow.querySelectorAll('.test');
                let shouldShow = false;

                tests.forEach(test => {
                    if (type === 'all') {
                        test.style.display = 'block';
                        shouldShow = true;
                    } else if (type === 'failed' && test.classList.contains('fail')) {
                        test.style.display = 'block';
                        shouldShow = true;
                    } else if (type === 'passed' && test.classList.contains('pass')) {
                        test.style.display = 'block';
                        shouldShow = true;
                    } else if (type === 'warnings' && test.classList.contains('warn')) {
                        test.style.display = 'block';
                        shouldShow = true;
                    } else {
                        test.style.display = 'none';
                    }
                });

                workflow.style.display = shouldShow ? 'block' : 'none';
            });
        }

        document.getElementById('searchBox').addEventListener('input', function(e) {
            const searchTerm = e.target.value.toLowerCase();
            document.querySelectorAll('.workflow').forEach(workflow => {
                const name = workflow.dataset.workflowName;
                workflow.style.display = name.includes(searchTerm) ? 'block' : 'none';
            });
        });
    </script>
</body>
</html>
"""

        with open(report_file, "w") as f:
            f.write(html_content)

        return str(report_file)

    def generate_json_report(self, output_dir: str) -> str:
        """Generate JSON report.

        Args:
            output_dir: Directory path where the JSON report file will be
                written. Created if it does not exist.

        Returns:
            Absolute path string to the generated JSON report file.

        """
        output_path = Path(output_dir)
        output_path.mkdir(parents=True, exist_ok=True)

        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        report_file = output_path / f"api_workflow_test_report_{timestamp}.json"

        report_data = {
            "generated_at": datetime.now().isoformat(),
            "total_workflows": len(self.all_results),
            "summary": {
                "total_tests": sum(len(r.tests) for r in self.all_results),
                "passed": sum(r.passed_count for r in self.all_results),
                "failed": sum(r.failed_count for r in self.all_results),
                "warnings": sum(r.warning_count for r in self.all_results),
            },
            "workflows": [
                {
                    "workflow_id": r.workflow_id,
                    "workflow_name": r.workflow_name,
                    "workflow_path": r.workflow_path,
                    "passed_count": r.passed_count,
                    "failed_count": r.failed_count,
                    "warning_count": r.warning_count,
                    "pass_rate": r.pass_rate,
                    "tests": [
                        {
                            "test_id": t.test_id,
                            "test_name": t.test_name,
                            "category": t.category,
                            "passed": t.passed,
                            "message": t.message,
                            "severity": t.severity,
                            "details": t.details,
                        }
                        for t in r.tests
                    ],
                }
                for r in self.all_results
            ],
        }

        with open(report_file, "w") as f:
            json.dump(report_data, f, indent=2)

        return str(report_file)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Test API workflows against best practices"
    )
    parser.add_argument("workflows_dir", help="Path to workflows directory")
    parser.add_argument(
        "--output-dir", default="./test-reports", help="Output directory for reports"
    )
    parser.add_argument("--json", action="store_true", help="Also generate JSON report")
    parser.add_argument("--debug", action="store_true", help="Enable debug logging")

    args = parser.parse_args()

    # Configure logging

    # Run tests
    tester = APIWorkflowTester(args.workflows_dir)
    results = tester.run_all_tests()

    if not results:
        return 1

    # Generate reports
    tester.generate_html_report(args.output_dir)

    if args.json:
        tester.generate_json_report(args.output_dir)

    # Analyze most common failures
    total_failed = sum(r.failed_count for r in results)
    if total_failed > 0:
        from collections import Counter

        failed_test_counter = Counter()

        for result in results:
            for test in result.tests:
                if not test.passed and test.severity == "error":
                    failed_test_counter[f"{test.test_id}: {test.test_name}"] += 1

        if failed_test_counter:
            for test_name, count in failed_test_counter.most_common(10):
                pass

    # Summary

    return 0 if total_failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
