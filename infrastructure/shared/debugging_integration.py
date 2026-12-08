"""Integration layer between the plusplus compiler and the debugging module."""

import sys
from pathlib import Path
from typing import Any
from contextvars import ContextVar

# Add debugging module to path
DEBUG_MODULE = Path(__file__).resolve().parents[5] / "debugging" / "src"
if DEBUG_MODULE.exists():
    sys.path.insert(0, str(DEBUG_MODULE))

from debugging import (
    DebugSession,
    Stage,
    Level,
    EventKind,
    Context,
)

# Global context variable to access debug session from anywhere in the call stack
_debug_session_context: ContextVar["CompilerDebugSession | None"] = ContextVar(
    "debug_session", default=None
)


def get_debug_session() -> "CompilerDebugSession | None":
    """Get the current debug session from context."""
    return _debug_session_context.get()


def set_debug_session(session: "CompilerDebugSession | None"):
    """Set the current debug session in context."""
    _debug_session_context.set(session)


class CompilerDebugSession:
    """Wrapper for DebugSession tailored to plusplus compilation needs."""

    def __init__(self, workspace: Path, input_dir: Path, task_id: str | None = None):
        """Initialize debugging session for a compilation run.

        Args:
            workspace: Output directory (will become git repository)
            input_dir: Input requirements directory
            task_id: Optional task identifier for tracking
        """
        self.workspace = workspace
        self.input_dir = input_dir
        self.session: DebugSession | None = None
        self._enabled = True

        try:
            # Compute input fingerprints
            from debugging import fingerprint_paths
            input_fingerprints = {}
            if (input_dir / "requirements.yaml").exists():
                input_fingerprints["requirements"] = fingerprint_paths(input_dir, ["requirements.yaml"])

            # Get compiler revision
            from debugging import git_revision
            compiler_root = Path(__file__).resolve().parents[2]
            compiler_revision = None
            try:
                compiler_revision = git_revision(compiler_root)
            except Exception:
                pass

            # Initialize session
            self.session = DebugSession.init(
                workspace=workspace,
                stage=Stage.CLONING,
                checks=None,  # Can add checks path later
                task_id=task_id,
                input_fingerprints=input_fingerprints,
                compiler_revision=compiler_revision,
                exclude=[
                    "node_modules/", "dist/", "build/", "coverage/",
                    "test-results/", "playwright-report/",
                    "backend/data/", "*.db", "*.db-wal", "*.db-shm",
                    "*.sqlite", "*.sqlite3",
                    ".env", ".env.*", "!.env.example",
                    "compiler.log", "model_calls.jsonl",
                    "compilation_events.jsonl", ".arc/model_logs/",
                    "__pycache__/", ".venv/",
                ],
            )
            print(f"[DEBUG SESSION] Initialized session {self.session.session_id}", flush=True)
        except Exception as error:
            print(f"[DEBUG SESSION WARNING] Failed to initialize: {error}", flush=True)
            self._enabled = False

    def log(self, kind: str, message: str, level: Level = Level.INFO, **context):
        """Log a structured event.

        Args:
            kind: Event kind/category
            message: Human-readable message
            level: Log level
            **context: Additional context (step, requirement_ids, attempt_id, etc.)
        """
        if not self._enabled or self.session is None:
            return

        try:
            # Extract parameters that match DebugSession.log signature
            log_params = {}
            if 'step' in context:
                log_params['step'] = context['step']
            if 'requirement_ids' in context:
                log_params['requirement_ids'] = context['requirement_ids']
            if 'attempt_id' in context:
                log_params['attempt_id'] = context['attempt_id']
            if 'commit_sha' in context:
                log_params['commit_sha'] = context['commit_sha']

            # Put remaining context in data
            data = {k: v for k, v in context.items()
                   if k not in ('step', 'requirement_ids', 'attempt_id', 'commit_sha')}

            self.session.log(
                event_type=kind,
                message=message,
                level=level,
                data=data if data else None,
                **log_params
            )
        except Exception as error:
            print(f"[DEBUG SESSION WARNING] Failed to log event: {error}", flush=True)

    def checkpoint(self, message: str, **details) -> str | None:
        """Create a git checkpoint with structured metadata.

        Args:
            message: Checkpoint description
            **details: Additional details to record

        Returns:
            Checkpoint ID or None if failed
        """
        if not self._enabled or self.session is None:
            return None

        try:
            cp = self.session.checkpoint(
                message=message,
                state=details  # Pass details as state
            )
            print(f"[DEBUG SESSION] Checkpoint {cp.id}: {message}", flush=True)
            return cp.id
        except Exception as error:
            print(f"[DEBUG SESSION WARNING] Failed to create checkpoint: {error}", flush=True)
            return None

    def checkpoint_stage_completion(self, stage: str, status: str, details: dict[str, Any]) -> str | None:
        """Create a checkpoint marking stage completion.

        Args:
            stage: Stage name
            status: Stage status (GREEN, FAILED, etc.)
            details: Stage execution details

        Returns:
            Checkpoint ID or None
        """
        message = f"[{stage}] Stage completion ({status})"
        # Avoid keyword argument conflicts by merging explicitly
        checkpoint_details = dict(details)
        checkpoint_details["stage"] = stage
        checkpoint_details["status"] = status
        return self.checkpoint(message, **checkpoint_details)

    def checkpoint_design_validated(self, stage: str, attempt: int, design_artifact: str) -> str | None:
        """Checkpoint after a valid design passes validation.

        Args:
            stage: Design stage name
            attempt: Attempt number
            design_artifact: Path to design artifact

        Returns:
            Checkpoint ID or None
        """
        message = f"[{stage}] Valid design (attempt {attempt})"
        return self.checkpoint(message, stage=stage, attempt=attempt, design_artifact=design_artifact)

    def checkpoint_implementation_validated(self, stage: str, iteration: int,
                                           checks: dict[str, Any], metadata: dict[str, Any]) -> str | None:
        """Checkpoint after implementation passes validation.

        Args:
            stage: Implementation stage name
            iteration: Iteration number
            checks: Validation check results
            metadata: Additional metadata

        Returns:
            Checkpoint ID or None
        """
        message = f"[{stage}] Valid implementation (iteration {iteration})"
        checkpoint_details = {
            "stage": stage,
            "iteration": iteration,
            "checks": checks,
            **metadata
        }
        return self.checkpoint(message, **checkpoint_details)

    def log_stage_start(self, stage: str):
        """Log stage start event."""
        self.log("stage_start", f"Starting stage: {stage}", level=Level.INFO, stage=stage)

    def log_stage_end(self, stage: str, status: str):
        """Log stage end event."""
        level = Level.INFO if status == "GREEN" else Level.ERROR
        self.log("stage_end", f"Stage {stage} finished: {status}", level=level,
                stage=stage, status=status)

    def log_design_attempt(self, stage: str, attempt: int, success: bool, error: str | None = None):
        """Log design attempt."""
        level = Level.INFO if success else Level.WARNING
        message = f"Design attempt {attempt}: {'success' if success else 'failed'}"
        self.log("design_attempt", message, level=level, stage=stage,
                attempt=attempt, success=success, error=error)

    def log_implementation_attempt(self, stage: str, iteration: int,
                                   checks: dict[str, Any], success: bool):
        """Log implementation attempt."""
        level = Level.INFO if success else Level.WARNING
        message = f"Implementation iteration {iteration}: {'passed' if success else 'failed'} validation"
        self.log("implementation_attempt", message, level=level, stage=stage,
                iteration=iteration, checks=checks, success=success)

    def log_model_call(self, stage: str, purpose: str, model: str, success: bool,
                      tokens: int | None = None, error: str | None = None):
        """Log model API call."""
        level = Level.INFO if success else Level.ERROR
        self.log("model_call", f"Model call for {purpose}: {model}", level=level,
                stage=stage, purpose=purpose, model=model, success=success,
                tokens=tokens, error=error)

    def log_validation_failure(self, stage: str, check_name: str, details: dict[str, Any]):
        """Log validation check failure."""
        self.log("validation_failure", f"Check {check_name} failed", level=Level.WARNING,
                stage=stage, check_name=check_name, **details)

    def close(self):
        """Close the debugging session."""
        if self.session is not None:
            print(f"[DEBUG SESSION] Session {self.session.session_id} complete", flush=True)

    def __enter__(self):
        """Enter context manager."""
        set_debug_session(self)
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        """Exit context manager."""
        self.close()
        set_debug_session(None)
        return False
