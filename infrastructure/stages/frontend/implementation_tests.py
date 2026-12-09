"""Prepare and run supplied E2E suites during frontend implementation."""

from pathlib import Path

from infrastructure.shared.project.dependencies import install_dependencies
from infrastructure.stages.frontend.source_tests import SourceTests, SourceE2EChecks, prepare_source_e2e
from infrastructure.stages.frontend.ui.testing import require_green
from infrastructure.shared.agent.feedback import CheckFailure


class FrontendImplementationWithTests:
    def __init__(self, input_dir: Path, output_dir: Path, arc_dir: Path, requirements):
        self.output_dir = output_dir
        self.arc_dir = arc_dir
        self.test_catalog = SourceTests(input_dir, output_dir, requirements)
        self.test_checks = None

    def prepare_tests(self):
        """Install the frontend workspace once, with test dependencies when needed."""
        self.test_catalog.publish(self.arc_dir)
        matched = [paths for paths in self.test_catalog.bindings.values() if paths]
        count = sum(map(len, matched))
        if count:
            self.test_catalog.merge_dependencies()
            prepare_source_e2e(self.output_dir)
        install_dependencies(self.output_dir)
        if count:
            checks = SourceE2EChecks(self.output_dir, self.test_catalog)
            checks.install_browser()
            self.test_checks = checks
        return {
            "status": "READY" if count else "NO_TESTS",
            "test_count": count,
            "matched_requirements": len(matched),
            "unmatched_tests": self.test_catalog.unmatched,
        }

    def run_requirement_tests(self, requirement_id: str):
        """Run a requirement's bound specs and distinguish execution from assertion failures."""
        paths = self.test_catalog.bindings.get(requirement_id, [])
        if not paths:
            return {"status": "NO_TESTS"}
        if self.test_checks is None:
            raise RuntimeError("Prepare the E2E environment before running supplied specs")

        result = self.test_checks.tests(paths)
        counts = {key: result.get(key, 0) for key in ("passed", "failed", "skipped", "flaky")}
        coverage = self.test_catalog.coverage(result, paths)
        missing = coverage["unexecuted_test_files"]
        execution_failed = result.get("errors") or (result["returncode"] and not counts["failed"])
        details = result.get("failures", [])
        if execution_failed:
            status = "EXECUTION_FAILED"
            details = [*result.get("errors", []), *details]
        else:
            try:
                require_green(result)
                status = "PASSED" if not missing else "EXECUTION_FAILED"
            except CheckFailure:
                status = "FAILED" if counts["failed"] and not missing else "EXECUTION_FAILED"
        if missing:
            details = [*details, "No cases ran in: " + ", ".join(missing)]
        return {
            "status": status, **counts, "total": sum(counts.values()), "details": details,
            "returncode": result["returncode"], "test_paths": paths,
            "stderr": result.get("stderr", "")[-1000:],
        }

    def prompt_specs(self, requirement_id: str) -> list[dict]:
        """Attach the bound specs as read-only acceptance evidence."""
        paths = self.test_catalog.bindings.get(requirement_id, [])
        if paths:
            self.test_catalog.verify()
        remaining = 16000
        specs = []
        for path in paths:
            source = (self.output_dir / path).read_text(encoding="utf-8-sig")
            if len(source) <= remaining:
                specs.append({"path": path, "source": source})
                remaining -= len(source)
            else:
                specs.append({"path": path, "note": "Read the full spec with read_file if needed."})
        return specs

    def get_test_feedback(self, test_result: dict) -> str:
        """Format reporter failures for a frontend implementation repair."""
        headline = f"Tests failed: {test_result['failed']}/{test_result['total']}"
        return "\n\n".join([headline, *(str(detail) for detail in test_result["details"][:5])])
