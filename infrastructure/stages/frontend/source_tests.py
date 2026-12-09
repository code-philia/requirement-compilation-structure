"""Import immutable requirement tests, binding filenames to exact requirement IDs."""

import hashlib
import json
import re
from pathlib import Path

from infrastructure.utils.files import save_bytes, save_json
from infrastructure.utils.files import save_text
from infrastructure.stages.frontend.triggers.testing import E2EChecks


ROOT = 'frontend/tests/e2e/source'
SUFFIXES = ('.spec.ts','.test.ts','.spec.tsx','.test.tsx','.spec.js','.test.js','.spec.mjs','.test.mjs')
EXCLUDED = {'node_modules','.git','test-results','playwright-report','__pycache__'}


class SourceTests:
    def __init__(self, input_dir, output, requirements, dependencies=None):
        self.output, self.source = Path(output).resolve(), Path(input_dir)/'tests'
        self.bindings = {rid:[] for rid in requirements}
        self.files, self.unmatched = {}, []
        self.specs = []

        if self.source.is_dir():
            for path in sorted(self.source.rglob('*')):
                parts = path.relative_to(self.source).parts
                if any(part in EXCLUDED or part.startswith('.') for part in parts) or path.name=='results.json':
                    continue
                if path.is_symlink():
                    raise ValueError('Source test bundle must use regular files: '+path.relative_to(self.source).as_posix())
                if not path.is_file():
                    continue

                # Keep run directories to preserve imports and same-named specs.
                target_path = ROOT+'/'+path.relative_to(self.source).as_posix()
                self.files[target_path] = hashlib.sha256(path.read_bytes()).hexdigest()

                suffix = next((suffix for suffix in SUFFIXES if path.name.endswith(suffix)),None)
                if suffix:
                    rid = path.name[:-len(suffix)]
                    self.specs.append(target_path)
                    if rid in self.bindings:
                        self.bindings[rid].append(target_path)
                    else:
                        self.unmatched.append({'id':rid,'test_path':target_path})
        self.projects = {}
        predecessors = {}
        for rid in self.bindings:
            required = set()
            for dependency in (dependencies or {}).get(rid, []):
                if dependency in self.projects:
                    required.add(dependency)
                else:
                    required.update(predecessors[dependency])
            predecessors[rid] = required
            if self.bindings[rid]:
                name = rid if re.fullmatch(r"[\w.-]+", rid) else "arc-" + hashlib.sha256(rid.encode()).hexdigest()[:16]
                self.projects[rid] = {"name": name, "files": self.bindings[rid],
                                      "dependencies": [self.projects[dep]["name"] for dep in self.projects
                                                       if dep in required]}

        self.manifest = {'mode':'supplied_source_tests','root':ROOT,'files':self.files,
            'requirements':self.bindings,
            'execution': {'workers': 1, 'projects': list(self.projects.values())},
            'unmatched_tests':self.unmatched,'binding_policy':'Exact filename stem equals requirement ID; no semantic guessing.'}

    def publish(self, arc_dir):
        # Replace only compiler-owned copies from the previous import, leaving the
        # source bundle and all other test directories untouched.
        previous = arc_dir/'frontend_source_tests.json'
        if previous.is_file():
            try:
                old = json.loads(previous.read_text())
            except ValueError:
                old = {}
            for relative in old.get('files',{}):
                path = self.output/relative
                if relative not in self.files and path.resolve().is_relative_to((self.output/ROOT).resolve()) and path.is_file():
                    path.unlink()

        for relative in self.files:
            source = self.source / Path(relative).relative_to(ROOT)
            target = self.output/relative

            if not target.resolve().is_relative_to(self.output) or any(parent.is_symlink() for parent in [target,*target.parents] if parent.is_relative_to(self.output)):
                raise ValueError('Source-test destination must not use symlinks: '+relative)

            save_bytes(target,source.read_bytes())

        save_json(previous,self.manifest)

    def merge_dependencies(self):
        """Add source dependencies without importing its npm scripts."""
        from infrastructure.stages.frontend.ui.runtime import PLAYWRIGHT_VERSION

        path = self.output / 'package.json'
        package = json.loads(path.read_text(encoding='utf-8-sig'))
        source_package = self.source / 'package.json'
        if source_package.is_file():
            declared = json.loads(source_package.read_text(encoding='utf-8-sig'))
            for section in ('dependencies','devDependencies'):
                for name,version in declared.get(section,{}).items():
                    if name not in package.get('dependencies',{}) and name not in package.get('devDependencies',{}):
                        package.setdefault('devDependencies',{})[name] = version
        if '@playwright/test' not in package.get('dependencies', {}):
            package.setdefault('devDependencies', {}).setdefault('@playwright/test', PLAYWRIGHT_VERSION)
        save_json(path, package)

    def selected(self, requirements):
        return sorted({path for rid in requirements for path in self.bindings.get(rid,[])})

    def verify(self):
        changed = [relative for relative,digest in self.files.items()
            if not (self.output/relative).is_file() or (self.output/relative).is_symlink()
            or not (self.output/relative).resolve().is_relative_to(self.output.resolve())
            or hashlib.sha256((self.output/relative).read_bytes()).hexdigest()!=digest]
        if changed:
            raise ValueError('Supplied tests/support/config are readonly; restore the source copies: '+', '.join(changed[:8]))

    def fingerprints(self, rid):
        selected = self.bindings.get(rid,[])
        # Helpers/config affect all consumers; unrelated spec edits need not rebuild
        # every requirement. A newly added same-ID spec changes this node's inputs.
        return {'tests':selected,'files':{path:digest for path,digest in self.files.items()
            if path in selected or path not in self.specs}}

    def cases_for(self, executed, files):
        return [case for case in executed.get('cases', []) if any(self._case_matches(case, path) for path in files)]

    @staticmethod
    def _case_matches(case, path):
        name = str(case.get("file", "")).replace("\\", "/")
        suffix = path.split('frontend/', 1)[-1]
        source_relative = Path(path).relative_to(ROOT).as_posix()
        return name in {path, suffix, source_relative} or name.endswith('/' + suffix)

    def coverage(self, executed, files=None):
        cases = executed.get('cases',[])
        not_executed = [path for path in (self.specs if files is None else files)
                        if not any(case.get("ran", True) and self._case_matches(case, path) for case in cases)]
        return {'status':'FAILED' if not_executed else 'GREEN',
            'basis':'Immutable source tests selected by requirement ID, not generated SCN assertions',
            'missing_requirements':[],'missing_scenarios':[],
            'unexecuted_test_files':not_executed,'unmatched_test_ids':self.unmatched,
            'note':'Coverage counts the selected source spec files.'}


def prepare_source_e2e(output):
    """Launch supplied specs through Playwright CLI with the host's own configuration."""
    from infrastructure.stages.frontend.triggers.e2e_runtime import prepare_e2e, CONFIG, CONFIG_SOURCE, RUNNER, RUNNER_SOURCE
    prepare_e2e(output)
    config = CONFIG_SOURCE.replace('testDir: "./tests/e2e"', 'testDir: "./tests/e2e/source"')
    project_config = r'''
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { fileURLToPath } from "node:url";
const workspace = fileURLToPath(new URL("../", import.meta.url));
const manifest = JSON.parse(readFileSync(resolve(workspace, ".arc/frontend_source_tests.json"), "utf8"));
const exactPath = (path: string) => new RegExp("^" + resolve(workspace, path)
  .replace(/[.*+?^${}()|[\]\\]/g, "\\$&") + "$");
const projects = manifest.execution.projects.map(
  ({ name, files, dependencies }: { name: string; files: string[]; dependencies: string[] }) =>
    ({ name, testMatch: files.map(exactPath), dependencies }));
'''
    config = config.replace("export default defineConfig({", project_config + "\nexport default defineConfig({\n  projects,")
    # Match the timeouts and viewport used by the supplied exploration suites.
    config = config.replace('timeout: 30000, expect: { timeout: 5000 },',
        'timeout: 180000, expect: { timeout: 30000 }, updateSnapshots: "none",')
    config = config.replace('browserName: "chromium", headless: true,',
        'browserName: "chromium", headless: true, viewport: { width: 1920, height: 1080 },\n'
        '    actionTimeout: 15000, navigationTimeout: 60000,')
    # No remote browser session/proxy may bypass login against the newly built app.
    runner = RUNNER_SOURCE.replace('ARC_E2E_DB_FILE: join(directory, "app.db")',
        'ARC_E2E_DB_FILE: join(directory, "app.db"), E2E_BASE_URL: `http://127.0.0.1:${frontend}`, '
        'E2E_STORAGE_STATE: "", E2E_PROXY: "", ARC_E2E_CHAIN: "1"')
    save_text(output/CONFIG,config)
    save_text(output/RUNNER,runner)


class SourceE2EChecks(E2EChecks):
    def __init__(self, output, catalog):
        import os
        super().__init__(output,timeout=int(os.getenv('SOURCE_TEST_TIMEOUT_SECONDS','1800')))
        if self.timeout<=0:
            raise ValueError('SOURCE_TEST_TIMEOUT_SECONDS must be positive')
        self.catalog = catalog

    def typecheck(self, files, full_source=True, *, test_roots=("frontend/tests/ui", "frontend/tests/e2e"),
                  source_files=("src/**/*.ts", "src/**/*.tsx")):
        self.catalog.verify()
        # The published suite runs through its Playwright transform, exactly as
        # declared by the source package. Do not impose the app's strict TS policy
        # on external test helpers; only production frontend sources are compiled here.
        return super().typecheck([], full_source=full_source, test_roots=test_roots, source_files=source_files)

    def tests(self, files):
        self.catalog.verify()
        selected = set(files)
        included = [set(project["files"]) for project in self.catalog.projects.values() if selected.intersection(project["files"])]
        if not selected or set().union(*included) != selected:
            raise ValueError('Select all bound source specs for each requested requirement')
        return super().tests(files)

    def test_filters(self, files):
        """Select a whole requirement and let Playwright run its prerequisite projects first."""
        selected = set(files)
        return [f'--project={project["name"]}' for project in self.catalog.projects.values()
                if selected.intersection(project["files"])]
