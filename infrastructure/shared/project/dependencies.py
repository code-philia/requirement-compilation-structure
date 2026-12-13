"""Install npm dependencies in the generated workspace."""

from collections import deque
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
from threading import Thread

from infrastructure.utils.processes import npm_command, start_process, stop_process
from infrastructure.utils.files import save_bytes, save_json


PACKAGE_NAME = re.compile(r"(?:@[a-z0-9][a-z0-9._-]*/)?[a-z0-9][a-z0-9._-]*")
REGISTRY_VERSION = re.compile(r"[a-zA-Z0-9^~<>=*|.+ -]+")
DEPENDENCY_FIELDS = ("dependencies", "devDependencies", "optionalDependencies", "peerDependencies")
_verified_installs = {}


def _install_state(output_dir, command):
    """Fingerprint the generated workspace's npm inputs and installed package inventory."""
    try:
        manifests = ("package.json", "backend/package.json", "frontend/package.json")
        root = json.loads((output_dir / manifests[0]).read_bytes())
        if root.get("workspaces") != ["backend", "frontend"]:
            return None
        lock = output_dir / "node_modules/.package-lock.json"
        packages = json.loads(lock.read_bytes())["packages"]
        if not packages or not (output_dir / "node_modules/.bin").is_dir():
            return None
        lockfiles = ("package-lock.json", "npm-shrinkwrap.json")
        if not any((output_dir / name).is_file() for name in lockfiles):
            return None
        inputs = (*manifests, *lockfiles, ".npmrc", "node_modules/.package-lock.json")
        state = tuple(hashlib.sha256((output_dir / name).read_bytes()).digest()
                      if (output_dir / name).is_file() else None for name in inputs)
        paths = [output_dir / name / "package.json" for name in packages if name]
        # Recording package manifests also detects removed workspaces or modified
        # packages after an unsuccessful install. Include the native SQLite binding.
        sqlite = _installed_manifest(output_dir, "backend", "better-sqlite3")
        if sqlite is not None:
            binding = sqlite.parent / "build/Release/better_sqlite3.node"
            if not binding.is_file():
                return None
            paths.append(binding)
        installed = tuple((stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)
                          for stat in (path.stat() for path in paths))
        npm_environment = tuple(sorted((key, value) for key, value in os.environ.items()
                                       if key.lower().startswith(("npm_config_", "node_"))
                                       or key in {"PATH", "NODE_ENV"}))
        return tuple(command), state, installed, npm_environment
    except (OSError, ValueError, TypeError, KeyError):
        return None


def _locked_workspace(root):
    """Prefer npm's local tarballs only for a matching generated workspace lock."""
    if (root / "npm-shrinkwrap.json").exists() or (root / ".npmrc").exists():
        return False
    if any(key.lower() in {"npm_config_prefer_online", "npm_config_prefer_offline", "npm_config_package_lock"}
           for key in os.environ):
        return False
    try:
        packages = json.loads((root / "package-lock.json").read_bytes())["packages"]
        for workspace in ("", "backend", "frontend"):
            manifest = json.loads((root / workspace / "package.json").read_bytes())
            locked = packages[workspace]
            if not workspace and manifest.get("workspaces") != ["backend", "frontend"]:
                return False
            if any(manifest.get(field) != locked.get(field) for field in (*DEPENDENCY_FIELDS, "workspaces")):
                return False
        return True
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        return False


def install_dependencies(output_dir: Path, *, force=False) -> None:
    """Install from the workspace root, reusing an unchanged successful install in this process."""
    output_dir = Path(output_dir).resolve()
    if not (output_dir / "package.json").is_file():
        raise ValueError("Run main.py --stage project_initialization before installing project dependencies")
    command = npm_command()
    if not force and output_dir in _verified_installs:
        before = _install_state(output_dir, command)
        if before is not None and before == _verified_installs[output_dir]:
            print(f"Reusing verified npm install in {output_dir}", flush=True)
            return
    _verified_installs.pop(output_dir, None)
    args = ["install", "--include=dev", "--no-audit", "--no-fund"]
    if not force and _locked_workspace(output_dir):
        args.append("--prefer-offline")
    print(f"Installing dependencies in {output_dir}: npm {' '.join(args)}", flush=True)
    tail = deque(maxlen=15)
    with start_process(
        [*command, *args],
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
    state = _install_state(output_dir, command)
    if state is not None:
        _verified_installs[output_dir] = state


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
        install_dependencies(output_dir, force=True)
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
