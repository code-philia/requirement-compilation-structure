"""Frontend implementation with E2E test validation.

This module extends the frontend implementation to include:
1. Build verification after implementation
2. E2E test execution for each requirement
3. Iterative fixes until tests pass
"""

import json
from pathlib import Path
from infrastructure.stages.frontend.source_tests import SourceTests, SourceE2EChecks, prepare_source_e2e
from infrastructure.utils.files import read_artifact


class FrontendImplementationWithTests:
    """Frontend implementation with E2E test validation."""

    def __init__(self, input_dir: Path, output_dir: Path, arc_dir: Path):
        """Initialize with test catalog.

        Args:
            input_dir: Input directory containing tests/
            output_dir: Output directory (project root)
            arc_dir: Arc directory for artifacts
        """
        self.input_dir = input_dir
        self.output_dir = output_dir
        self.arc_dir = arc_dir

        # Load test catalog
        requirements = read_artifact(arc_dir, "requirements.json")
        from infrastructure.stages.requirements.tree import RequirementTree
        tree = RequirementTree(requirements)

        self.test_catalog = SourceTests(input_dir, output_dir, tree.leaves)
        self.test_checks = None

    def prepare_tests(self):
        """Prepare test environment.

        Returns:
            Status of preparation
        """
        # Publish tests to output directory
        self.test_catalog.publish(self.arc_dir)

        # Initialize E2E checks
        backend = read_artifact(self.arc_dir, "backend_design.json")
        prepare_source_e2e(self.output_dir, backend, self.test_catalog, self.arc_dir)

        self.test_checks = SourceE2EChecks(self.output_dir, self.test_catalog)

        # Install Playwright browser (optional - will retry at test time if fails)
        browser_installed = False
        if self.test_catalog.specs:
            try:
                self.test_checks.install_browser()
                browser_installed = True
            except Exception as e:
                # Browser installation failed, but we can continue
                # It will be retried when tests actually run
                print(f"Warning: Playwright browser installation failed: {e}")
                print("Tests will attempt to install browser when they run")

        return {
            "status": "READY",
            "test_count": len(self.test_catalog.specs),
            "browser_installed": browser_installed,
            "matched_requirements": sum(1 for bindings in self.test_catalog.bindings.values() if bindings),
            "unmatched_tests": len(self.test_catalog.unmatched)
        }

    def verify_build(self):
        """Verify frontend build compiles.

        Returns:
            Build result with status and errors
        """
        from infrastructure.stages.backend.testing import BackendChecks
        checks = BackendChecks(self.output_dir)

        # Run npm run build
        result = checks.run_command("npm run build", cwd=self.output_dir / "frontend")

        return {
            "status": "SUCCESS" if result['returncode'] == 0 else "FAILED",
            "returncode": result['returncode'],
            "stdout": result.get('stdout', ''),
            "stderr": result.get('stderr', '')
        }

    def run_requirement_tests(self, requirement_id: str):
        """Run E2E tests for a specific requirement.

        Args:
            requirement_id: Requirement ID to test

        Returns:
            Test result with status and details
        """
        if not self.test_checks:
            return {
                "status": "NOT_READY",
                "error": "Test environment not prepared (browser installation may have failed)"
            }

        # Get test paths for this requirement
        test_paths = self.test_catalog.bindings.get(requirement_id, [])

        if not test_paths:
            return {
                "status": "NO_TESTS",
                "message": f"No tests found for {requirement_id}",
                "note": f"{len(self.test_catalog.unmatched)} unmatched test files exist for other requirements"
            }

        # Run tests using tests() method
        result = self.test_checks.tests(test_paths)

        # Calculate total tests
        total = result.get('passed', 0) + result.get('failed', 0) + result.get('skipped', 0)
        passed = result.get('passed', 0)
        failed = result.get('failed', 0)

        # Determine status
        if total == 0:
            status = "NO_TESTS"  # No tests actually ran
        elif failed > 0:
            status = "FAILED"
        else:
            status = "PASSED"

        return {
            "status": status,
            "total": total,
            "passed": passed,
            "failed": failed,
            "details": result.get('failures', []),  # Use 'failures' from parse_playwright_result
            "test_paths": test_paths
        }

    def get_test_feedback(self, test_result: dict) -> str:
        """Generate feedback for agent to fix failing tests.

        Args:
            test_result: Test result from run_requirement_tests

        Returns:
            Feedback string for agent
        """
        if test_result['status'] == 'PASSED':
            return "All tests passed!"

        feedback = f"Tests failed: {test_result['failed']}/{test_result['total']}\n\n"

        for detail in test_result.get('details', [])[:5]:  # First 5 failures
            feedback += f"Test: {detail.get('title', 'Unknown')}\n"
            feedback += f"Error: {detail.get('error', 'Unknown error')}\n"
            feedback += f"Location: {detail.get('location', 'Unknown')}\n\n"

        feedback += "\nFix the implementation to make these tests pass."

        return feedback
