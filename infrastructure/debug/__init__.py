"""Local compiler checkpoints and the scope of the next model request."""

from contextlib import contextmanager
from contextvars import ContextVar
from hashlib import sha256
import json
from pathlib import Path
import subprocess

_session = ContextVar("plusplus_session", default=None)
_scope = ContextVar("plusplus_scope", default={})
LOGS = ("compiler.log", "model_calls.jsonl", "compilation_events.jsonl")
EXCLUDES = (
    "/.debug/", "/.clone/", "/.arc/model_logs/", "/.arc/runtime_recovery/",
    "node_modules/", "dist/", "build/", "coverage/", "test-results/", "playwright-report/",
    "/backend/data/", "*.db", "*.db-*", "*.sqlite*", ".env", ".env.*", "!.env.example",
    "__pycache__/", ".venv/", *LOGS,
)


def git(root, *args):
    result = subprocess.run(
        ["git", "-c", "user.name=plusplus", "-c", "user.email=plusplus@localhost",
         "-c", "commit.gpgsign=false", *args], cwd=root, capture_output=True,
    )
    if result.returncode:
        raise ValueError(result.stderr.decode(errors="replace").strip() or f"git {args[0]} failed")
    return result.stdout.decode("utf-8", errors="replace").strip()


def require_repository(root):
    if not (root / ".git").exists() or Path(git(root, "rev-parse", "--show-toplevel")).resolve() != root:
        raise ValueError(f"Expected a standalone Git workspace at {root}")


def get_debug_session():
    return _session.get()


def get_debug_call_context():
    return _scope.get()


def set_debug_call_context(*, stage=None, step=None, requirement_ids=()):
    if _session.get():
        return _scope.set(dict(stage=stage or _session.get().stage, step=step,
                               requirement_ids=tuple(requirement_ids)))


def checkpoint(ids, step, status=None):
    session = _session.get()
    if session:
        session.checkpoint(f"[{session.stage}] {step} {', '.join(ids)}",
                           requirement_ids=ids, step=step, status=status)


@contextmanager
def batch_scope(ids):
    token = set_debug_call_context(step="design_batch", requirement_ids=ids)
    try:
        yield
    finally:
        if token is not None:
            checkpoint(list(ids), "design_batch")
            _scope.reset(token)


def offsets(root):
    return {name: (root / name).stat().st_size if (root / name).exists() else 0 for name in LOGS}


def read_span(root, name, start, end):
    if name not in LOGS or not 0 <= start <= end:
        raise ValueError("Invalid log range")
    with (root / name).open("rb") as stream:
        stream.seek(start)
        data = stream.read(end - start)
    if len(data) != end - start:
        raise ValueError(f"Truncated {name}")
    return data


class CompilerDebugSession:
    """Small Git metadata records point to exact, append-only log ranges."""

    def __init__(self, workspace, task_id, start):
        self.workspace = workspace
        self.run_id = task_id
        self.start = start
        self.stage = "compiler"
        self.errors = []
        self.pending = {}
        self.git_error = None
        try:
            if not (workspace / ".git").exists():
                git(workspace, "init", "-q")
            require_repository(workspace)
            exclude = workspace / git(workspace, "rev-parse", "--git-path", "info/exclude")
            exclude.parent.mkdir(parents=True, exist_ok=True)
            existing = exclude.read_text().splitlines() if exclude.exists() else []
            missing = [line for line in EXCLUDES if line not in existing]
            if missing:
                with exclude.open("a") as stream:
                    stream.write("\n" + "\n".join(missing) + "\n")
        except (OSError, ValueError) as error:
            # Model and compiler logs remain useful when Git cannot own the workspace.
            self.git_error = str(error)
            self.errors.append(self.git_error)
            print(f"[DEBUG WARNING] Git checkpoints unavailable: {error}", flush=True)

    def __enter__(self):
        self.token = _session.set(self)
        self.scope_token = _scope.set({})
        return self

    def __exit__(self, *exc):
        _scope.reset(self.scope_token)
        _session.reset(self.token)


    def checkpoint(self, message, *, stage=None, requirement_id=None, requirement_ids=(),
                   step=None, phase=None, status=None, task=None, **details):
        if self.git_error:
            return
        try:
            root = self.workspace
            stage = stage or self.stage
            ids = [requirement_id] if requirement_id else list(requirement_ids)
            step = step or phase or task or "implementation"
            end = offsets(root)
            logs = {}
            for name in LOGS:
                if end[name] != self.start[name]:
                    data = read_span(root, name, self.start[name], end[name])
                    logs[name] = [self.start[name], end[name], sha256(data).hexdigest()]
            # A single proposal can feed several later, independently accepted leaves.
            shared = [self.pending[rid] for rid in ids if rid in self.pending]
            meta = dict(run=self.run_id, stage=stage, step=step, requirements=ids,
                        status=status, logs=logs, batches=list(dict.fromkeys(shared)),
                        details=details)
            # Keep the subject useful in `git log --oneline`: requirements first,
            # then the compiler stage and its concrete step. Preserve the full
            # requirement list in the body when a batch would make the subject long.
            subject_ids = ids
            if len(", ".join(ids)) > 72:
                subject_ids = ids[:3]
                suffix = f", +{len(ids) - len(subject_ids)} more"
            else:
                suffix = ""
            scope = ", ".join(subject_ids) + suffix if ids else "workspace"
            subject = f"{scope} | {stage}/{step}"
            if len(subject) > 200:
                subject = subject[:197].rstrip() + "..."
            description = message.replace("\n", " ").strip()
            if description.startswith(f"[{stage}]"):
                description = description[len(stage) + 2:].strip()
            body = [description] if description and description != subject else []
            body.append(json.dumps(meta, ensure_ascii=False))
            # .git/info/exclude owns generated and bulky paths. Passing those
            # ignored paths as explicit exclusions makes `git add` fail with
            # ignored-path warnings on some Git versions.
            git(root, "add", "-A", "--", ".")
            artifacts = [p.relative_to(root).as_posix() for p in (root / ".arc").glob("*.json")]
            if artifacts:
                git(root, "add", "-f", "--", *artifacts)
            git(root, "commit", "-q", "--allow-empty", "-m", subject,
                "-m", "\n\n".join(body))
            self.start = end
            if step == "design_batch":
                sha = git(root, "rev-parse", "HEAD")
                self.pending.update(dict.fromkeys(ids, sha))
            else:
                for rid in ids:
                    self.pending.pop(rid, None)
        except (OSError, ValueError, TypeError) as error:
            self.errors.append(str(error))
            print(f"[DEBUG WARNING] {error}", flush=True)
        finally:
            set_debug_call_context(stage=self.stage, step=self.stage)


__all__ = [
    "CompilerDebugSession", "batch_scope", "checkpoint", "get_debug_call_context",
    "get_debug_session", "offsets", "read_span", "set_debug_call_context",
]
