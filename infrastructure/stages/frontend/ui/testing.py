"""Deterministic UI existence suites and bounded browser/typecheck commands."""

from infrastructure.shared.agent.feedback import CheckFailure
from infrastructure.stages.frontend.browser import CHROMIUM_RESOLVER, publish_chromium_resolver
from infrastructure.stages.frontend.triggers.trace import failed_case_requests

import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import tempfile

from infrastructure.utils.processes import capture_process, npm_command

def require_green(result: dict) -> None:
    """Require passing actual browser assertions with no reported runtime errors."""
    if result["returncode"] or result.get("errors") or not result.get("passed") or result.get("failed") or result.get("skipped") or result.get("flaky") or result.get("expected_failures") or result.get("failures"):
        raise CheckFailure("UI checks are not GREEN", result)


def parse_playwright_result(result: dict, include_files: bool = False, output: Path | None = None) -> dict:
    """Parse the Playwright JSON reporter into counts, failures, runtime errors, and optional per-file totals."""
    try:
        report = json.loads(result.pop("stdout"))
    except (ValueError, KeyError) as error:
        raise ValueError(f"Playwright did not return its JSON report: {result['output']}") from error
    failures = []
    files = {}
    cases = []
    expected_failures = []
    contexts = []
    network = []
    navigation = []

    def visit(suite, parents=()):
        """Accumulate nested Playwright suite/spec results into the normalized browser-check report."""
        titles = (*parents,suite.get("title",""))
        for spec in suite.get("specs", []):
            filename = spec.get("file", suite.get("file", ""))
            files[filename] = files.get(filename, 0) + len(spec.get("tests", []))
            for test in spec.get("tests", []):
                cases.append({"title":" ".join((*titles,spec.get("title",""))),"file":filename,
                              "status":test.get("status"),
                              "ran":any(run.get("status") != "skipped" for run in test.get("results", []))})
                if test.get('status')=='expected' and test.get('expectedStatus','passed')=='passed':
                    for annotation in test.get('annotations',[]):
                        if annotation.get('type')=='arc-navigation':
                            try:
                                evidence = json.loads(annotation.get('description',''))
                                if isinstance(evidence,dict) and isinstance(evidence.get('to'),str):
                                    navigation.append({'file':filename,'title':spec.get('title',''),
                                        **{key:evidence[key] for key in ('from','to','reload','history') if key in evidence}})
                            except (ValueError,TypeError):
                                pass  # Optional evidence is advisory; it never changes test verdicts.
                if test.get("expectedStatus","passed") != "passed":
                    expected_failures.append(spec.get("title",""))
                for run in test.get("results", []):
                    if run.get("status") not in {"passed", "skipped"}:
                        failures.append("\n".join(item.get("message", "") for item in run.get("errors", [])) + "\nTest file: " + filename)
                        for attachment in run.get("attachments",[]):
                            if output is None or not attachment.get("path"):continue
                            path=Path(attachment["path"])
                            if not path.is_absolute():path=output/path
                            if path.is_symlink():continue
                            resolved=path.resolve()
                            if not any(resolved.is_relative_to(root.resolve()) for root in (output/"frontend/test-results",output/"test-results")):continue
                            if path.name == "trace.zip" and len(network) < 4:
                                requests = failed_case_requests(resolved)
                                if requests:
                                    network.append({"file": filename, "case": spec.get("title", ""), "requests": requests})
                            elif path.suffix.lower() in {".md", ".txt"} and len(contexts) < 3 and resolved.is_file():
                                with resolved.open(encoding="utf-8",errors="replace") as stream:content=stream.read(6000)
                                contexts.append({"path":resolved.relative_to(output.resolve()).as_posix(),"content":content})
        for child in suite.get("suites", []):
            visit(child,titles)

    for suite in report.get("suites", []):
        visit(suite)
    stats = report.get("stats", {})
    if isinstance(stats.get("duration"), (int, float)):
        result["test_seconds"] = stats["duration"] / 1000
    result.update({"passed": stats.get("expected", 0), "failed": stats.get("unexpected", 0),
        "skipped": stats.get("skipped", 0), "flaky": stats.get("flaky", 0),
        "errors": report.get("errors", []), "failures": failures})
    if expected_failures:
        result["expected_failures"] = expected_failures
    if include_files:
        result["files"] = files
        result["cases"] = cases
    if contexts:
        result["failure_contexts"] = contexts
    if network:
        result["failure_network"] = network
    if navigation:
        result['navigation'] = navigation
    result["output"] = json.dumps({key: value for key, value in result.items() if key != "output"}, ensure_ascii=False, indent=2)[-24000:]
    return result


class FrontendChecks:
    """Compiler-owned browser installation, TypeScript, Playwright, and workspace build commands."""
    def __init__(self, output: Path, timeout: int = 600) -> None:
        """Bind browser/build checks to the generated workspace and locate Node.js and npm."""
        self.output, self.timeout = output.resolve(), timeout
        self.node = shutil.which("node")
        if not self.node:
            raise ValueError("Node.js is required for UI checks")
        self.node = str(Path(self.node).resolve())

    def execute(self, args: list[str], timeout: int | None = None, env: dict | None = None, executable: str | None = None) -> dict:
        """Run a fixed check command, capture its output, and stop its process group on timeout or interruption."""
        try:
            return capture_process([executable or self.node, *args], cwd=self.output,
                timeout=timeout or self.timeout, env=env)
        except subprocess.TimeoutExpired as error:
            raise ValueError(f"Frontend check timed out after {timeout or self.timeout}s") from error

    def install_browser(self) -> None:
        """Reuse an installed Chromium, downloading the workspace version only when needed."""
        if not (self.output / CHROMIUM_RESOLVER).is_file():
            publish_chromium_resolver(self.output)
        probe = self.execute([CHROMIUM_RESOLVER], timeout=60)
        if probe["returncode"]:
            raise ValueError(f"Unable to locate Chromium: {probe['output']}")
        browser = json.loads(probe["stdout"])
        if browser:
            print(f"Using installed Chromium: {browser}", flush=True)
            return
        print("Installing Playwright Chromium browser...", flush=True)
        result = self.execute(["node_modules/@playwright/test/cli.js", "install", "chromium"], timeout=600)
        print(result["output"], flush=True)
        if result["returncode"]:
            raise ValueError("Playwright Chromium installation failed; install its OS libraries if reported above")

    def typecheck(self, files: list[str], *, test_roots=("frontend/tests/ui",), source_files=("src/**/*.ts", "src/**/*.tsx")) -> dict:
        """Compile selected frontend/test roots with a temporary TypeScript configuration, then remove that configuration."""
        includes = list(source_files)
        for relative in files:
            path = (self.output / relative).resolve()
            if not any(path.is_relative_to(self.output / root) for root in test_roots):
                raise ValueError("Typecheck only the supplied frontend test roots")
            includes.append(path.relative_to(self.output / "frontend").as_posix())
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", newline="\n", suffix=".json", prefix=".tsconfig-ui-", dir=self.output / "frontend", delete=False) as config:
            path = Path(config.name)
            json.dump({"extends": "./tsconfig.json", "compilerOptions": {"types": ["vite/client", "node"], "forceConsistentCasingInFileNames": True}, "include": includes}, config)
        try:
            result = self.execute(["node_modules/typescript/bin/tsc", "--noEmit", "--noCheck", "false", "--strict", "true", "-p", str(path)])
            result.pop("stdout", None)
            return result
        finally:
            path.unlink(missing_ok=True)

    def tests(self, files: list[str]) -> dict:
        """Run selected UI-existence specs with Playwright and normalize the reporter output."""
        if not files:
            raise ValueError("Do not run an empty UI suite")
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            port = listener.getsockname()[1]
        env = {**os.environ, "ARC_UI_PORT": str(port)}
        result = self.execute(["node_modules/@playwright/test/cli.js", "test", "--config", "frontend/playwright.ui.config.ts", *files], env=env)
        return parse_playwright_result(result,output=self.output)

    def build(self) -> dict:
        """Run the generated workspace's frontend and backend build command and return the captured result."""
        command = npm_command()
        return self.execute([*command[1:], "run", "build"], executable=command[0])
