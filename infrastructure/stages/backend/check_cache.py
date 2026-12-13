"""Reuse successful checks only while all backend sources and inputs remain identical."""

import hashlib
from pathlib import Path

from infrastructure.shared.agent.files import source_paths


class BackendCheckCache:
    """In-memory per-run cache; failed checks and prior runs are never reused."""

    def __init__(self, output, checks, *, builds=None):
        self.builds = builds
        self.output, self.checks = Path(output), checks
        self.results = {}
        self.stats = {'executed': 0, 'reused': 0}

    def fingerprint(self, *, include_handoff=False):
        digest = hashlib.sha256()
        paths = set(source_paths(self.output, 'backend'))
        # Compiler-owned frontend handoff, never executable backend input. Publishing
        # accepted documentation must not invalidate identical cumulative checks.
        if not include_handoff:
            paths.discard('backend/src/api/endpoints.json')
        paths.update({'package.json', 'package-lock.json', 'npm-shrinkwrap.json'})
        if include_handoff:
            paths.update({".npmrc", "node_modules/.package-lock.json",
                          "node_modules/typescript/bin/tsc", "node_modules/typescript/lib/tsc.js",
                          "node_modules/typescript/lib/_tsc.js"})
        for relative in sorted(paths):
            path = self.output / relative
            if path.is_file() and not path.is_symlink():
                data = path.read_bytes()
                digest.update(relative.encode())
                digest.update(b'\0')
                digest.update(hashlib.sha256(data).digest())
        return digest.hexdigest()

    def build(self):
        """Reuse the latest successful build only when its inputs and emitted files match."""
        if self.builds is not None:
            result = self.builds.build("backend")
            self.stats["reused" if result["reused"] else "executed"] += 1
            return result
        inputs = self.fingerprint(include_handoff=True)
        dist = self.output / "backend/dist"

        def emitted():
            if not dist.is_dir():
                return None
            files = sorted(path for path in dist.rglob("*") if path.is_file())
            return tuple((path, hashlib.sha256(path.read_bytes()).digest()) for path in files) or None

        previous = self.results.get("build")
        if previous is not None and inputs == previous[0] and emitted() == previous[1]:
            self.stats["reused"] += 1
            return {**previous[2], "reused_unchanged_sources": True}
        self.results.pop("build", None)
        self.stats["executed"] += 1
        result = self.checks.build()
        outputs = emitted() if result["returncode"] == 0 else None
        if outputs and inputs == self.fingerprint(include_handoff=True):
            self.results["build"] = (inputs, outputs, dict(result))
        return result

    def database_fingerprint(self):
        """Only persistence/bootstrap inputs invalidate successful startup checks."""
        paths = set(source_paths(self.output, 'backend/src/db'))
        paths.update(source_paths(self.output, 'backend/src/auth'))
        paths.update(source_paths(self.output, 'backend/scripts'))
        paths.update({'package.json','package-lock.json','backend/package.json','backend/tsconfig.json'})
        value = hashlib.sha256()
        for relative in sorted(paths):
            path = self.output/relative
            if path.is_file():
                value.update(relative.encode())
                value.update(b'\0')
                value.update(hashlib.sha256(path.read_bytes()).digest())
        return value.hexdigest()

    def run(self, kind, files=None):
        selected = None if files is None else tuple(sorted(set(files)))
        fingerprint = self.database_fingerprint if kind=='initialize_database' else self.fingerprint
        key = (kind, selected, fingerprint())
        if key in self.results:
            self.stats['reused'] += 1
            return {**self.results[key], 'reused_unchanged_sources': True}
        self.stats['executed'] += 1
        result = getattr(self.checks, kind)(None if selected is None else list(selected))
        # Capture before execution; the check must not mutate its own source inputs.
        if (result.get('returncode') == 0 and (kind != 'tests' or result.get('pass', 0) > 0)
                and not any(result.get(k) for k in ('fail', 'skipped', 'todo'))):
            if key[2] == fingerprint():
                self.results[key] = dict(result)
        return result
