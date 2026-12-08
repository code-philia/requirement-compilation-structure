"""Install npm dependencies in the generated workspace."""

from collections import deque
import json
from pathlib import Path
import re
import subprocess
from threading import Thread

from infrastructure.utils.processes import npm_command, start_process, stop_process
from infrastructure.utils.files import save_bytes, save_json


PACKAGE_NAME = re.compile(r"(?:@[a-z0-9][a-z0-9._-]*/)?[a-z0-9][a-z0-9._-]*")
REGISTRY_VERSION = re.compile(r"[a-zA-Z0-9^~<>=*|.+ -]+")
DEPENDENCY_FIELDS = ("dependencies", "devDependencies", "optionalDependencies", "peerDependencies")


def install_dependencies(output_dir: Path) -> None:
    """Run npm install in the generated workspace, stream its output, and fail on timeout or nonzero exit."""
    if not (output_dir / "package.json").is_file():
        raise ValueError("Run main.py --stage project_initialization before installing project dependencies")
    command = npm_command()
    print(f"Installing dependencies in {output_dir}: npm install --include=dev --no-audit --no-fund", flush=True)
    tail = deque(maxlen=15)
    with start_process(
        [*command, "install", "--include=dev", "--no-audit", "--no-fund"],
        cwd=output_dir, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        text=True, encoding="utf-8", errors="replace", bufsize=1,
    ) as process:
        # Forward child output through Python so the console log also receives it.
        def forward_output():
            """Forward npm output through Python so both the terminal and compiler.log receive it."""
            for line in process.stdout:
                print(line, end="", flush=True)
                tail.append(line)

        reader = Thread(target=forward_output, daemon=True)
        reader.start()
        try:
            process.wait(timeout=600)
        except subprocess.TimeoutExpired as error:
            stop_process(process)
            raise RuntimeError("npm install timed out after 600 seconds") from error
        except BaseException:
            stop_process(process)
            raise
        finally:
            reader.join()
        if process.returncode:
            raise RuntimeError(f"npm install failed with exit code {process.returncode}\n{''.join(tail)[-3000:]}")


def _installed_manifest(output_dir, workspace, name):
    for directory in (output_dir / workspace, output_dir):
        path = directory / "node_modules" / name / "package.json"
        if path.is_file():
            return path
    return None


def add_workspace_dependencies(output_dir: Path, workspace: str, packages: list[dict]) -> dict:
    """Declare registry packages in one workspace, then install from the workspace root."""
    output_dir = Path(output_dir).resolve()
    if workspace not in {"frontend", "backend"}:
        raise ValueError("Choose the frontend or backend workspace")
    if not isinstance(packages, list) or not packages:
        raise ValueError("Supply a nonempty packages array")
    manifest = output_dir / workspace / "package.json"
    original = manifest.read_bytes()
    package = json.loads(original.decode("utf-8-sig"))
    requested = {}
    for item in packages:
        if not isinstance(item, dict) or set(item) != {"name", "version", "kind", "reason"}:
            raise ValueError("Each dependency needs name, version, kind and reason")
        name, version, kind, reason = (item[key] for key in ("name", "version", "kind", "reason"))
        if not isinstance(name, str) or len(name) > 214 or not PACKAGE_NAME.fullmatch(name) or name in requested:
            raise ValueError(f"Invalid or duplicate registry package name: {name!r}")
        if not isinstance(version, str) or not version.strip() or not REGISTRY_VERSION.fullmatch(version):
            raise ValueError(f"{name}: use an npm registry version, range or tag")
        if kind not in ("runtime", "dev") or not isinstance(reason, str) or not reason.strip():
            raise ValueError(f"{name}: supply kind=runtime or dev and the implementation reason")
        requested[name] = (version.strip(), kind, reason.strip())

    added, declarations = [], {}
    for name, (version, kind, reason) in requested.items():
        existing = next((field for field in DEPENDENCY_FIELDS if name in package.get(field, {})), None)
        field = existing or ("dependencies" if kind == "runtime" else "devDependencies")
        if existing is None:
            package.setdefault(field, {})[name] = version
            added.append(name)
        declarations[name] = {"section": field, "version": package[field][name], "reason": reason}

    relative = manifest.relative_to(output_dir).as_posix()
    installed = {name: _installed_manifest(output_dir, workspace, name) for name in requested}
    if not added and all(installed.values()):
        for name, path in installed.items():
            declarations[name]["installed_version"] = json.loads(path.read_text(encoding="utf-8-sig")).get("version")
        return {"status": "ALREADY_AVAILABLE", "manifest": relative, "packages": declarations}
    lockfiles = {path: path.read_bytes() if path.is_file() else None
                 for path in (output_dir / "package-lock.json", output_dir / "npm-shrinkwrap.json")}
    try:
        if added:
            save_json(manifest, package)
        install_dependencies(output_dir)
        installed = {name: _installed_manifest(output_dir, workspace, name) for name in requested}
        missing = [name for name, path in installed.items() if path is None]
        if missing:
            raise RuntimeError(f"npm install finished without these workspace packages: {', '.join(missing)}")
        for name, path in installed.items():
            declarations[name]["installed_version"] = json.loads(path.read_text(encoding="utf-8-sig")).get("version")
    except BaseException:
        if added:
            save_bytes(manifest, original)
        for path, before in lockfiles.items():
            if before is None:
                path.unlink(missing_ok=True)
            elif not path.is_file() or path.read_bytes() != before:
                save_bytes(path, before)
        raise
    return {"status": "INSTALLED", "manifest": relative, "added": added, "packages": declarations}
