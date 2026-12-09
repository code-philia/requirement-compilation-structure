"""Prepare and run supplied E2E suites during frontend implementation."""

from pathlib import Path

from infrastructure.shared.project.dependencies import install_dependencies
from infrastructure.stages.frontend.source_tests import SourceTests, SourceE2EChecks, prepare_source_e2e


class FrontendImplementationWithTests:
    def __init__(self, input_dir: Path, output_dir: Path, arc_dir: Path, tree):
        self.output_dir = output_dir
        self.arc_dir = arc_dir
        self.test_catalog = SourceTests(input_dir, output_dir, tree.leaves, tree.leaf_dependencies)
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
        cases = self.test_catalog.cases_for(result, paths)
        counts = {key: sum(case["status"] == outcome for case in cases) for key, outcome in
                  (("passed", "expected"), ("failed", "unexpected"), ("skipped", "skipped"), ("flaky", "flaky"))}
        failed_dependencies = [case for case in result.get("cases", []) if case not in cases
                               and case["status"] in {"unexpected", "skipped", "flaky"}]
        coverage = self.test_catalog.coverage(result, paths)
        missing = coverage["unexecuted_test_files"]
        details = result.get("failures", [])
        if result.get("errors"):
            status = "EXECUTION_FAILED"
            details = [*result.get("errors", []), *details]
        elif failed_dependencies and missing:
            status = "PREREQUISITE_FAILED"
            details = [*details, "Prerequisite cases did not pass: " +
                       ", ".join(dict.fromkeys(case["file"] for case in failed_dependencies))]
        elif (counts["failed"] or counts["flaky"]) and not missing:
            status = "FAILED"
        elif counts["passed"] and not missing and not counts["skipped"] and not result["returncode"] and not result.get("expected_failures"):
            status = "PASSED"
        else:
            status = "EXECUTION_FAILED"
        if missing:
            details = [*details, "No cases ran in: " + ", ".join(missing)]
        return {
            "status": status, **counts, "total": sum(counts.values()), "details": details,
            "returncode": result["returncode"], "test_paths": paths,
            "stderr": result.get("stderr", "")[-1000:],
            "failure_network": result.get("failure_network", []),
            "failure_contexts": result.get("failure_contexts", []),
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
        snapshots = [f'Page snapshot ({item["path"]}):\n{item["content"][-2500:]}'
                     for item in test_result.get("failure_contexts", [])[:2]]
        return "\n\n".join([headline, *(str(detail) for detail in test_result["details"][:5]), *snapshots])
