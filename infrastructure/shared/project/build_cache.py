"""One compilation's successful npm builds. Runtime probes are never cached."""
import hashlib
import json
import os
from pathlib import Path
from time import monotonic

from infrastructure.shared.project.dependencies import _install_state
from infrastructure.utils.processes import capture_process, npm_command


LAYERS = ("frontend", "backend")
TEMPLATES = Path(__file__).parent / "templates"


def _scripts(directory):
    manifest = json.loads((directory / "package.json").read_bytes())
    scripts = manifest.get("scripts", {})
    return (manifest.get("name"), manifest.get("workspaces"), *(scripts.get(key) for key in ("prebuild", "build", "postbuild")))


def _tree(directory, *, skip=()):
    """Hash relative names and bytes. A linked or unreadable tree cannot prove a hit."""
    if directory.is_symlink() or not directory.is_dir():
        raise ValueError("Missing or linked build tree")
    def fail(error):
        raise error
    digest = hashlib.sha256()
    for parent, dirs, names in os.walk(directory, onerror=fail):
        if Path(parent) == directory:
            dirs[:] = [name for name in dirs if name not in skip]
        dirs.sort()
        for name in dirs + sorted(names):
            path = Path(parent) / name
            if path.is_symlink():
                raise ValueError("Linked build input")
            digest.update(path.relative_to(directory).as_posix().encode() + b"\0")
            if path.is_file():
                digest.update(hashlib.sha256(path.read_bytes()).digest())
    return digest.digest()


class WorkspaceBuildCache:
    def __init__(self, output):
        self.root = Path(output).resolve()
        self.success = {}
        self.stats = {name: {"executed": 0, "reused": 0, "seconds": 0.0}
                      for name in (*LAYERS, "workspace")}

    def _standard(self):
        try:
            return all(_scripts(self.root / name) == _scripts(TEMPLATES / name)
                       for name in ("", *LAYERS))
        except (OSError, ValueError, AttributeError):
            return False

    def _inputs(self, layer, command):
        try:
            installed = _install_state(self.root, command)
            if installed is None:
                return None
            directory = self.root / layer
            skip = {"dist", "node_modules", "test-results", "playwright-report"}
            if layer == "backend":
                skip.add("data")
            source = _tree(directory, skip=skip)
            configs = {p for p in self.root.iterdir() if p.is_file() and (
                p.name.startswith((".env", ".npmrc", "tsconfig", "vite.config", "postcss.config",
                                   "tailwind.config")) or p.suffix == ".json")}
            for base in (directory, self.root):
                for name in (".bin/tsc", ".bin/vite", "typescript", "vite", "@vitejs", "@tailwindcss",
                             "esbuild", "rollup", "tailwindcss"):
                    tool = base / "node_modules" / name
                    if tool.exists():
                        configs.add(tool)
            configs.update(Path(part) for part in command)
            # Modifying a compiler file in place does not touch the package directory.
            for package in tuple(configs):
                if package.is_dir():
                    configs.update(p for p in package.rglob("*") if p.is_file())
            tools = []
            for path in sorted(configs):
                stat = path.stat()
                tools.append((str(path), stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns))
            env = hashlib.sha256(json.dumps(sorted(os.environ.items())).encode()).digest()
            return installed, source, tools, env
        except (OSError, ValueError):
            return None

    def _outputs(self, layer):
        directory = self.root / layer / "dist"
        entry = "index.html" if layer == "frontend" else "server.js"
        try:
            if (directory / entry).is_file():
                return _tree(directory)
        except (OSError, ValueError):
            pass
        return None

    def build(self, layer=None):
        """Split only the template's exact workspace script, preserving its order and hooks."""
        command = npm_command()
        standard = self._standard()
        if layer is None and standard:
            results = []
            for name in LAYERS:
                result = self._build(name, command, True)
                if result["returncode"]:
                    return result
                results.append(result)
            return {**result, "reused": all(item["reused"] for item in results)}
        if not standard:
            self.success.clear()
        return self._build(layer, command, standard)

    def _build(self, layer, command, standard):
        name = layer or "workspace"
        stats = self.stats[name]
        start = monotonic()
        try:
            inputs = self._inputs(layer, command) if standard else None
            previous = self.success.get(name)
            if inputs is not None and previous and inputs == previous[0] and self._outputs(layer) == previous[1]:
                stats["reused"] += 1
                print(f"[CHECK] Reusing verified {name} build", flush=True)
                return {"returncode": 0, "reused": True, "stdout": "", "stderr": "", "output": ""}
            self.success.pop(name, None)
            stats["executed"] += 1
            args = [*command, "run", "build"]
            cwd = self.root
            if standard or layer == "backend":
                args.extend(["-w", f"@arc/{layer}"])
            elif layer:
                cwd = self.root / layer
            result = capture_process(args, cwd=cwd, timeout=180)
            if result["returncode"] == 0 and inputs is not None and inputs == self._inputs(layer, command):
                emitted = self._outputs(layer)
                if emitted is not None:
                    self.success[name] = (inputs, emitted)
            return {**result, "reused": False}
        finally:
            stats["seconds"] += monotonic() - start
