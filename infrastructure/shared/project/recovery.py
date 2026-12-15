"""Retain the latest buildable, startable application while recording rejected edits."""

import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
from tempfile import TemporaryDirectory
import time
from urllib.request import Request, urlopen

from infrastructure.shared.project.build_cache import WorkspaceBuildCache
from infrastructure.shared.agent.files import EXCLUDED
from infrastructure.shared.project.authorization_matrix import MATRIX_FILES
from infrastructure.shared.project.dependencies import install_dependencies
from infrastructure.utils.files import read_artifact, save_json
from infrastructure.utils.processes import start_process, stop_process


def application_files(output):
    paths = set()
    for root in ("backend", "frontend"):
        for directory, folders, files in os.walk(output / root):
            folders[:] = [name for name in folders if name not in EXCLUDED | {"tests", "data", "test-results", "playwright-report"}
                          and not name.startswith(".") and not (Path(directory) / name).is_symlink()]
            for name in files:
                path = Path(directory) / name
                if not name.startswith(".") and not path.is_symlink():
                    paths.add(path.relative_to(output).as_posix())
    paths.update(name for name in ("package.json", "package-lock.json", "tsconfig.json") if (output / name).is_file())
    return sorted(paths)


def verify_application(output, builds=None):
    """Build and probe the actual server on a disposable database and ephemeral port."""
    try:
        build = (builds or WorkspaceBuildCache(output)).build()
        if build["returncode"]:
            return {"status": "FAILED", "phase": "build", "diagnostics": build["output"]}
        with TemporaryDirectory(prefix="runtime-", dir=output / ".arc") as temporary:
            directory = Path(temporary)
            database = directory / "app.db"
            existing = Path(os.environ.get("DATABASE_URL", str(output / "backend/data/app.db")))
            if not existing.is_absolute():
                existing = output / existing
            if existing.is_file():
                with sqlite3.connect(existing.resolve().as_uri() + "?mode=ro", uri=True) as source:
                    with sqlite3.connect(database) as target:
                        source.backup(target)
            log = directory / "server.log"
            with log.open("wb") as stream:
                process = start_process(["node", "backend/dist/server.js"], cwd=output,
                    env={"DATABASE_URL": str(database), "PORT": "0"},
                    stdout=stream, stderr=subprocess.STDOUT)
                try:
                    deadline = time.monotonic() + 30
                    while time.monotonic() < deadline and process.poll() is None:
                        message = log.read_text(encoding="utf-8", errors="replace")
                        match = re.search(r"Application listening at http://localhost:(\d+)", message)
                        if match:
                            base = f"http://127.0.0.1:{match[1]}"
                            with urlopen(base + "/api/health", timeout=3) as response:
                                if response.status != 200:
                                    raise ValueError("Health endpoint did not return 200")
                            # Probe the public page as a browser navigation. Some
                            # applications also expose a JSON view at GET / and
                            # select the response using Accept and Fetch Metadata.
                            homepage = Request(base + "/", headers={
                                "Accept": "text/html,application/xhtml+xml",
                                "Sec-Fetch-Dest": "document",
                                "Sec-Fetch-Mode": "navigate",
                            })
                            with urlopen(homepage, timeout=3) as response:
                                media = response.headers.get("Content-Type", "").split(";", 1)[0].strip().lower()
                                if response.status != 200 or media != "text/html":
                                    raise ValueError(
                                        f"GET / with Accept: text/html returned HTTP {response.status}, "
                                        f"Content-Type {media or '(missing)'}. Expected HTTP 200 HTML. "
                                        "Check whether a JSON handler intercepts navigation before the SPA fallback.")
                            return {"status": "PASSED", "build": "PASSED", "startup": "PASSED",
                                    "build_reused": build["reused"]}
                        time.sleep(0.1)
                    return {"status": "FAILED", "phase": "startup", "diagnostics": log.read_text(errors="replace")[-8000:]}
                finally:
                    stop_process(process)
    except Exception as error:
        return {"status": "FAILED", "diagnostics": str(error)}


class ApplicationRecovery:
    def __init__(self, output, builds=None):
        self.builds = builds or WorkspaceBuildCache(output)
        self.output = Path(output)
        self.directory = self.output / ".arc/runtime_recovery"
        self.directory.mkdir(parents=True, exist_ok=True)
        self.snapshot = self.directory / "accepted"
        previous = self.directory / "previous"
        if not self.snapshot.exists() and previous.exists():
            previous.rename(self.snapshot)

    def checkpoint(self, label, *, restore=True):
        result = verify_application(self.output, self.builds)
        manifest = self.snapshot / "manifest.json"
        if result["status"] == "PASSED":
            with TemporaryDirectory(dir=self.directory) as temporary:
                pending = Path(temporary) / "accepted"
                paths = application_files(self.output)
                for relative in paths:
                    target = pending / "files" / relative
                    target.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(self.output / relative, target)
                save_json(pending / "manifest.json", {"label": label, "files": paths})
                previous = self.directory / "previous"
                if previous.exists():
                    shutil.rmtree(previous)
                if self.snapshot.exists():
                    self.snapshot.rename(previous)
                try:
                    pending.rename(self.snapshot)
                except BaseException:
                    if previous.exists():
                        previous.rename(self.snapshot)
                    raise
                if previous.exists():
                    shutil.rmtree(previous)
            return result
        if not restore or not manifest.is_file():
            return result
        accepted = read_artifact(self.snapshot, "manifest.json")
        stage = label.split("/", 1)[0]
        from infrastructure.stages.frontend.triggers.e2e_runtime import RUNTIME_FILES

        def owned(relative):
            if relative in RUNTIME_FILES:
                return False
            if stage == "implement_frontend":
                return relative.startswith("frontend/") or relative == "package-lock.json"
            if stage == "implement_backend":
                return relative == "package-lock.json" or (
                    relative.startswith("backend/") and not relative.startswith("backend/src/db/")
                    and relative not in MATRIX_FILES
                )
            return True

        rejected = self.directory / f"rejected-{time.time_ns()}"
        current = application_files(self.output)
        for relative in current:
            target = rejected / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(self.output / relative, target)
        save_json(rejected / "failure.json", {"label": label, "verification": result})
        for relative in set(current) - set(accepted["files"]):
            if owned(relative):
                (self.output / relative).unlink()
        for relative in accepted["files"]:
            if not owned(relative):
                continue
            target = self.output / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(self.snapshot / "files" / relative, target)
        for relative in ("backend/dist", "frontend/dist"):
            if not owned(relative):
                continue
            directory = self.output / relative
            if directory.is_dir() and not directory.is_symlink():
                shutil.rmtree(directory)
        try:
            install_dependencies(self.output)
            verified = verify_application(self.output, self.builds)
        except Exception as error:
            verified = {"status": "FAILED", "diagnostics": str(error)}
        return {**verified, "restored": True, "restored_from": accepted["label"],
                "rejected_sources": str(rejected), "failed_candidate": result}
