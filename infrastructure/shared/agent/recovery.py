"""Isolate failed implementation tasks and complete independent final checks."""

from contextlib import contextmanager
from fractions import Fraction
import re
from uuid import uuid4

from infrastructure.shared.agent.agent import AgentLoopExhausted
from infrastructure.shared.agent.files import EXCLUDED
from infrastructure.utils.files import save_bytes, save_json
from infrastructure.utils.presentation.events import task_scope
from infrastructure.shared.debugging_integration import get_debug_session


def _snapshot(output, extra_paths=()):
    paths = {path.relative_to(output).as_posix()
        for root in ("backend/src", "backend/tests", "frontend/src", "frontend/tests")
        for path in (output / root).rglob("*") if path.is_file() and not path.is_symlink()
        and not any(part in EXCLUDED or part.startswith(".") for part in path.relative_to(output).parts)}
    index = ".arc/requirement_files.json"
    paths.update(relative for relative in extra_paths if (output/relative).is_file()
        and not (output/relative).is_symlink() and (output/relative).resolve().is_relative_to(output.resolve()))
    if (output / index).is_file():
        paths.add(index)
    return {path: (output / path).read_bytes() for path in paths}


class VerificationBudgetExhausted(AgentLoopExhausted):
    """The task used its verification retries without passing acceptance."""


class RequirementSkipped(AgentLoopExhausted):
    """A requirement cannot be implemented against the published inputs."""


class TaskRecovery:
    def __init__(self, output, extra_paths):
        self.output = output
        self.extra_paths = extra_paths
        self.best_runnable = None
        self.best_score = None
        self.evidence = None
        self.metadata = None

    def record_runnable(self, checks, iteration, metadata=None):
        """Keep the source state with the strongest browser test result."""
        e2e = {key: checks["e2e"].get(key, 0) for key in ("passed", "failed", "skipped", "flaky")}
        total = sum(e2e.values())
        pass_rate = Fraction(e2e["passed"], total) if total else Fraction(0)
        score = (pass_rate, e2e["passed"], -e2e["failed"], -e2e["skipped"], -e2e["flaky"])
        if self.best_score is not None and score < self.best_score:
            return
        self.best_runnable = _snapshot(self.output, self.extra_paths)
        self.best_score = score
        self.metadata = metadata
        self.evidence = {
            "iteration": iteration,
            "typecheck": "GREEN",
            "e2e": {**e2e, "total": total, "pass_rate": float(pass_rate)},
        }
        if "build" in checks:
            self.evidence["build"] = "GREEN"

        # Log to debugging session
        debug_session = get_debug_session()
        if debug_session:
            debug_session.log_implementation_attempt(
                stage=metadata.get("stage", "unknown") if metadata else "unknown",
                iteration=iteration,
                checks=self.evidence,
                success=True
            )
            debug_session.checkpoint_implementation_validated(
                stage=metadata.get("stage", "unknown") if metadata else "unknown",
                iteration=iteration,
                checks=self.evidence,
                metadata=metadata or {}
            )

    def record_compiled(self, checks, iteration, metadata):
        """Keep the latest backend checkpoint whose compile and startup checks pass."""
        self.best_runnable = _snapshot(self.output, self.extra_paths)
        self.metadata = metadata
        self.evidence = {"iteration": iteration,
            **{name: "GREEN" for name in ("typecheck", "build", "database_initialization")
               if checks.get(name, {}).get("returncode") == 0}}

        # Log to debugging session
        debug_session = get_debug_session()
        if debug_session:
            debug_session.log_implementation_attempt(
                stage=metadata.get("stage", "unknown") if metadata else "unknown",
                iteration=iteration,
                checks=self.evidence,
                success=True
            )
            debug_session.checkpoint_implementation_validated(
                stage=metadata.get("stage", "unknown") if metadata else "unknown",
                iteration=iteration,
                checks=self.evidence,
                metadata=metadata or {}
            )


@contextmanager
def implementation_task(output, entry, console, label, *, extra_paths=()):
    """Archive the failed attempt and restore a task-local recovery point.

    Missing prerequisites are checked before this boundary. Disk errors, interrupts,
    and unexpected compiler exceptions propagate; they are not business failures.
    """
    with task_scope(label, entry.get("requirements"), result=entry):
        before = _snapshot(output, extra_paths)
        recovery = TaskRecovery(output, extra_paths)
        try:
            yield recovery
        except (ValueError, RuntimeError, TypeError, KeyError, AttributeError, IndexError) as error:
            after = _snapshot(output, extra_paths)
            changed = {path for path in before.keys() | after.keys() if before.get(path) != after.get(path)}
            name = re.sub(r"[^\w.-]+", "_", label).strip("._")[:100] or "task"
            directory = output / ".arc/failures" / f"{name}.{uuid4().hex[:8]}"
            for path in sorted(changed):
                if path in after:
                    save_bytes(directory / "files" / path, after[path])
            failure = {"status": "FAILED", "task": label, "phase": entry.get("status"),
                "requirements": entry.get("requirements", []),
                "error": str(error), "error_type": type(error).__name__, "turns": getattr(error, "turns", 0),
                "feedback": getattr(error, "feedback", None), "changed_files": sorted(changed),
                "deleted_files": sorted(changed - after.keys()),
                "archive": directory.relative_to(output).as_posix()}
            skipped = isinstance(error, (RequirementSkipped, VerificationBudgetExhausted))
            if skipped:
                failure["disposition"] = "skipped"
            keep_runnable = skipped and recovery.best_runnable is not None
            restored = recovery.best_runnable if keep_runnable else before
            restored_paths = sorted(path for path in restored.keys() | after.keys()
                if restored.get(path) != after.get(path))
            failure["rollback"] = {"target": "best_runnable" if keep_runnable else "task_baseline",
                "restored_files": restored_paths}
            if keep_runnable:
                failure["rollback"]["checkpoint"] = recovery.evidence
                failure["rollback"]["retained_files"] = sorted(path for path in before.keys() | restored.keys()
                    if before.get(path) != restored.get(path))
            save_json(directory / "failure.json", failure)
            for path in restored_paths:
                if path in restored:
                    save_bytes(output / path, restored[path])
                else:
                    (output / path).unlink(missing_ok=True)
            entry.update(failure)
            target = "task baseline"
            if keep_runnable:
                target = ("runnable checkpoint with the highest test pass rate" if "e2e" in recovery.evidence
                    else "last verified backend checkpoint")
            console.show(label + " | FAILED; continuing", str(error) + f"\nRestored {target}. Failure archive: " + failure["archive"])
            # Use debugging module checkpoint
            debug_session = get_debug_session()
            if debug_session:
                debug_session.checkpoint(
                    f"{label}: Archive failed attempt and restore {target}",
                    task=label, action=f"Archive failed attempt and restore {target}",
                    status="FAILED", details=failure
                )
        except BaseException as error:
            # Use debugging module checkpoint
            debug_session = get_debug_session()
            if debug_session:
                debug_session.checkpoint(
                    f"{label}: Record interrupted implementation task",
                    task=label, action="Record interrupted implementation task",
                    status="INTERRUPTED" if isinstance(error, KeyboardInterrupt) else "FAILED",
                    details={"error": str(error), "error_type": type(error).__name__}
                )
            raise
        else:
            # Use debugging module checkpoint
            debug_session = get_debug_session()
            if debug_session:
                debug_session.checkpoint(
                    f"{label}: Publish accepted implementation task",
                    task=label, action="Publish accepted implementation task",
                    status=entry.get("status", "GREEN"), details=entry
                )


def final_checks(console, **checks):
    """Attempt every final compiler/test/build check even if an earlier check fails."""
    results = {}
    for name, (action, accept) in checks.items():
        result = None
        try:
            result = action()
            if result.get("returncode"):
                raise ValueError(result.get("output", f"{name} failed"))
            if accept:
                accept(result)
            results[name] = {"status": "GREEN", "result": result}
        except (ValueError, RuntimeError) as error:
            results[name] = {"status": "FAILED", "result": result, "error": str(error)}
        console.show("Final verification | " + name + " | " + results[name]["status"],
            results[name].get("error") or (result or {}).get("output", "Passed"))
        # Use debugging module checkpoint
        debug_session = get_debug_session()
        if debug_session:
            debug_session.checkpoint(
                f"final verification: Run {name}",
                task="final verification", action="Run " + name,
                status=results[name]["status"], details=results[name]
            )
    return results


def complete_report(report, entries, verification):
    """Separate completion of the process from successful acceptance."""
    report["failures"] = [dict(entry) for entry in entries if entry.get("status") == "FAILED"]
    report["verification"] = verification
    report["status"] = ("COMPLETED_WITH_FAILURES" if report["failures"]
        or any(check["status"] == "FAILED" for check in verification.values()) else "GREEN")
    return report
