"""Prepare and run supplied E2E suites during frontend implementation."""

from pathlib import Path

from infrastructure.shared.project.dependencies import install_dependencies
from infrastructure.stages.frontend.triggers.e2e_runtime import RUNTIME_FILES
from infrastructure.stages.frontend.source_tests import SourceTests, SourceE2EChecks, prepare_source_e2e


class FrontendImplementationWithTests:
    def __init__(self, input_dir: Path, output_dir: Path, arc_dir: Path, tree):
        self.output_dir = output_dir
        self.arc_dir = arc_dir
        self.preparation_error = None
        try:
            self.test_catalog = SourceTests(input_dir, output_dir, tree.leaves)
        except Exception as error:
            self.test_catalog = None
            self.preparation_error = str(error)
        self.test_checks = None

    def test_paths(self, requirement_id):
        return self.test_catalog.bindings.get(requirement_id, []) if self.test_catalog else []

    def prepare_tests(self):
        """Install the frontend workspace once, with test dependencies when needed."""
        if self.test_catalog is None:
            raise ValueError(self.preparation_error)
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

    def run_requirement_tests(self, requirement_id: str, *, fail_fast=False):
        """Run a requirement's bound specs and distinguish execution from assertion failures."""
        paths = self.test_paths(requirement_id)
        if self.preparation_error:
            return {"status": "EXECUTION_FAILED", "failed": 0, "total": 0,
                    "test_paths": paths, "details": [self.preparation_error]}
        if not paths:
            return {"status": "NO_TESTS"}
        if self.test_checks is None:
            return {"status": "EXECUTION_FAILED", "failed": 0, "total": 0,
                    "test_paths": paths, "details": ["E2E preparation failed; supplied specs were not executed"]}

        # Keep all bound files selected, even when probing an intermediate repair.
        fail_fast = fail_fast and len(paths) == 1
        try:
            if any(not (self.output_dir / path).is_file() for path in RUNTIME_FILES):
                prepare_source_e2e(self.output_dir)
            result = self.test_checks.tests(paths, fail_fast=True) if fail_fast else self.test_checks.tests(paths)
        except Exception as error:
            return {"status": "EXECUTION_FAILED", "failed": 0, "total": 0,
                    "test_paths": paths, "details": [str(error)]}
        cases = self.test_catalog.cases_for(result, paths)
        counts = {key: sum(case["status"] == outcome for case in cases) for key, outcome in
                  (("passed", "expected"), ("failed", "unexpected"), ("skipped", "skipped"), ("flaky", "flaky"))}
        coverage = self.test_catalog.coverage(result, paths)
        missing = coverage["unexecuted_test_files"]
        details = result.get("failures", [])
        errors = result.get("errors", [])
        if fail_fast and counts["failed"]:
            # Only Playwright's expected stop message is harmless. Preserve runner errors.
            errors = [error for error in errors if "Testing stopped early after 1 maximum allowed failures"
                      not in str(error)]
        if errors:
            status = "EXECUTION_FAILED"
            details = [*errors, *details]
        elif (counts["failed"] or counts["flaky"]) and not missing:
            status = "FAILED"
        elif (cases and counts["passed"] == len(cases) and not missing
              and all(case.get("ran", True) for case in cases)
              and not result["returncode"] and not result.get("expected_failures")):
            status = "PASSED"
        else:
            status = "EXECUTION_FAILED"
        if missing:
            details = [*details, "No cases ran in: " + ", ".join(missing)]
        return {
            "status": status, **counts, "total": sum(counts.values()), "details": details,
            "fail_fast": fail_fast,
            "returncode": result["returncode"], "test_paths": paths,
            "stderr": result.get("stderr", "")[-1000:],
            "failure_network": result.get("failure_network", []),
            "failure_contexts": result.get("failure_contexts", []),
        }

    def prompt_specs(self, requirement_id: str) -> list[dict]:
        """Attach the bound specs as read-only acceptance evidence."""
        paths = self.test_paths(requirement_id)
        if paths and not self.preparation_error:
            self.test_catalog.verify()
        remaining = 16000
        specs = []
        for path in paths:
            target = self.output_dir / path
            if self.preparation_error:
                from infrastructure.stages.frontend.source_tests import ROOT
                target = self.test_catalog.source / Path(path).relative_to(ROOT)
            source = target.read_text(encoding="utf-8-sig")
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
