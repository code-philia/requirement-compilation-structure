"""Author and repair requirement-owned HTTP suites through one native-tool conversation."""

import hashlib
import json
import re
from functools import partial
from pathlib import Path

from infrastructure.stages.backend.testing import canonical_contract, project_test_requirement as _test_requirement
from infrastructure.stages.obligations import BACKEND_RULES, schema_context
from infrastructure.shared.agent import AgentTool, BaseAgent
from infrastructure.shared.agent.workspace_focus import WorkspaceFocus
from infrastructure.shared.agent.context import inline_sources, request_sites
from infrastructure.shared.agent.implementation_context import context_tool, encode, read_section
from infrastructure.shared.agent.implementation_history import bounded_history
from infrastructure.shared.agent.files import source_paths
from infrastructure.shared.agent.tools import FileTools
from infrastructure.shared.project.authentication import contract
from infrastructure.shared.tools import create_file_tools_for_agent
from infrastructure.stages.backend.primitive_links import CONTRACT_FIELDS, fields
from infrastructure.utils.files import save_bytes, save_json


PROMPT = BACKEND_RULES + """
These tests precede implementation. New routes may not exist yet. Start from the
accepted contracts. Do not search for an unimplemented handler to infer expectations.
Use prior_suites and existing_route_locations only for shared fixture details.
For any needed dependency or workflow with read_context, fetch that section first.
Policy rows use the supplied column order. All rows apply with their original scope.
Author complete TypeScript node:test files in test_directory. Choose the filenames, test count,
scenario grouping, fixtures and assertions. Cover each accepted API primitive with at least one
successful real HTTP call. Also preserve each distinct source-backed scenario outcome,
including reads, rejected mutations and state transitions. One successful call per API is
not complete workflow coverage. Use the requirement's Given/When/Then, pre/postconditions,
input/output schemas and canonical database facts to choose valid inputs and independent
expected outcomes.
Use support_helpers directly for fixtures, session setup and response checks. Read prior_suites
examples only for unfamiliar shared API patterns. Their case titles describe the suite as a whole.
Group independent scenarios into focused, responsibility-named suites (~400 lines each).
Reuse fixture helpers. Keep dependent steps together. Read needed setup,
assertions and helper definitions by explicit start_line and end_line in the same response.
Never import another suite or count its coverage toward this requirement. Preserve distinct scenario
assertions for shared API IDs. For documented input boundaries, authorization scope,
and rejected mutations assert the exact outcome and absence of unwanted writes.
After successful mutations verify persisted state through a fresh read where observable.

For a direct child of test_directory, follow this list example. Adapt the ID, Given,
session and assertion to the actual fixture and expected outcome.
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { createContractTest } from '../../support/contract.js'
test('list the prepared items', async t => {
  const { request } = createContractTest(t, import.meta.url)
  const { body } = await request('api-items', { status: 200, query: { page: 1 } })
  assert.deepEqual(body, { items: [], total: 0 })
})
createContractTest returns { database, baseURL, account, request }.
request(apiId, options) uses the supplied RequestOptions shape (internal, do not import).
Use body for JSON or rawBody for raw data. session supplies Cookie and X-CSRF-Token.
It sends the real
request using the primitive's method and path, checks status and validates successful JSON responses
against the accepted response schema. Reuse those assertions. For read-only or rejected requests
compare a scoped, ordered DB snapshot before and after with assert.deepStrictEqual. For inserts
compare findGiven with independent expected values. request returns {response, body}, body is unknown.
Choose the expected status from the contract and narrow body as needed for business assertions.
Use the returned response for text, headers, redirects or downloads. Assert business values and
side effects using observed data and the requirement. Never derive expectations from the actual
response, weaken assertions to match implementation, or double-cast through unknown.

database is a disposable better-sqlite3 snapshot. account() selects bootstrap only.
account(username) selects a matching source account. Both throw if unavailable.
fixturePasswordHash is exported alongside createContractTest for password-based Given records.
Import fixture and session helpers from ../../support/helpers.js. When using loginSession, first check
that its protocol matches the supplied auth contract. Without an available account, create isolated Given identities via the designed registration API
or matching schema fixtures. Follow the actual login/session primitives, including their identifiers.
authentication.enabled indicates the starter only. Disabled does not rule out application login.
Keep fixtures independent and avoid relying on a separate test's changes. Do not import implementation,
reset the database, contact external origins, spawn processes, mock responses, or embed credentials.

Use supplied_sources for table definitions, seeds and existing tests. test_directory_files
lists existing suite files at task start. An empty list means create the first suite directly.
When revisiting a suite, read any missing test sources before editing. Preserve valid
assertions and scenarios, adapting only what the accepted contract or evidence requires.
support_helpers gives actual signatures from backend/tests/support/helpers.ts. Use these
without rediscovery. Read relevant_seed_files only for missing fixture facts.
request accepts :id or {id} via params. Use only declared API IDs. A 2xx/3xx
request records coverage. Each test opens the suite database with FK checks on.
Start writing from this interface and request_options. Only read an exact missing
harness detail. prior_suites excerpts are partial examples of existing calls.
The host compiles strict TypeScript and runs node:test. Skip broad
exploration of manifests, boot scripts, seed files and route implementations. Check a specific
fixture or dependency only when its details matter. Batch independent reads. Batch related edits and
call finish_tests last in that response with all runnable files for this requirement. The host checks
TypeScript and runs the submitted suite on the real backend. In a repair turn, edit the diagnosed tests
and resubmit the complete suite. Preserve the accepted contract and other scenarios.
"""

SUPPORT = (Path(__file__).resolve().parents[2]
           / "shared/project/templates/backend/tests/support/contract.ts")
SUPPORT_PATH = "backend/tests/support/contract.ts"


HELPERS_PATH = "backend/tests/support/helpers.ts"
HELPER_PURPOSES = {
    "loginSession": "POST /api/auth/login, requires cookie and csrfToken",
    "sessionIdentity": "GET /api/auth/me for the active session",
    "sessionRequest": "returns raw Response, updates session cookies and CSRF",
    "insertGiven": "returns inserted values plus generated id where supported. Supply required columns and FK parents first",
    "findGiven": "find one unambiguous fixture or undefined",
    "ensureGiven": "reuse or insert by non-null PK/UNIQUE, reject conflicting values",
    "ownGiven": "insert record_access for a fixture",
    "prepareGiven": "label setup errors as fixture failures",
    "readResponse": "read status, headers, text and parsed body once",
}


def helper_index(output):
    """Only advertise helpers available in the actual project's support module."""
    path = output / HELPERS_PATH
    if not path.is_file() or path.is_symlink():
        return {}
    signatures = {}
    source = path.read_text(encoding="utf-8")
    for declaration in re.findall(r"^export (interface \w+[^{\n]*\{[^{}]*\})", source, re.M):
        signatures[" ".join(declaration.split())] = "exported type"
    # The session helper splits its parameter list across lines.
    for line in re.sub(r",\n[ \t]+", ", ", source).splitlines():
        match = re.match(r"export (?:async )?function (\w+)", line)
        if match and match[1] in HELPER_PURPOSES and line.endswith(" {"):
            signatures[line.removeprefix("export ").removesuffix(" {")] = HELPER_PURPOSES[match[1]]
    return signatures


def suite_examples(files, suites, limit=1600):
    """Include actual call sites only for previously verified, identical API contracts."""
    for suite in suites:
        for path in suite["files"]:
            if not files.can_read(path) or not path.endswith(".test.ts"):
                continue
            target = files.path(path)
            if not target.is_file() or target.stat().st_size > 1_000_000:
                continue
            content = target.read_text(encoding="utf-8")
            lines = content.splitlines()
            for aid, number in request_sites(content):
                if aid not in suite["shared_apis"]:
                    continue
                start = max(number - 1, 1)
                snippet = "\n".join(lines[start - 1:number + 3])
                if len(snippet) <= limit:
                    suite["example"] = {"path": path, "line": start, "excerpt": snippet}
                    limit -= len(snippet)
                    break
            if "example" in suite:
                break


def shared_suites(prior, rid, apis):
    """Select a bounded set of read-only examples with matching HTTP contracts."""
    current = {api["id"]: api for api in apis}
    examples = []
    for owner, entry in prior.items():
        checks = entry.get("checks", {}).get("test", {})
        if owner == rid or entry.get("status") != "COMPLETE" or checks.get("status") != "PASSED":
            continue
        suite = entry.get("test_generation", {})
        matches = []
        for api in suite.get("api_contracts", []):
            aid = api["id"]
            if aid in current and aid in checks.get("covered_api_ids", []) and all(
                    api.get(k) == current[aid].get(k) for k in CONTRACT_FIELDS | {"signature"}):
                matches.append(aid)
        if matches:
            examples.append({"owner": owner, "shared_apis": matches, "files": suite["files"][:4],
                             "suite_cases": [case["title"][:160] for case in checks.get("cases", [])[:6]]})
    return sorted(examples, key=lambda row: -len(row["shared_apis"]))[:3]


def api_primitives(primitives):
    return [primitive for primitive in primitives if primitive["type"] == "api"]


def author_evidence(requirement, sections):
    """Keep local scenarios, direct dependencies and policy facts in view."""
    task = dict(_test_requirement(requirement))
    evidence = task.get("backend_evidence")
    if evidence:
        current = evidence.get("requirement", {})
        direct = set(current.get("dependencies", []))
        dependencies = evidence.get("dependency_context", [])
        if len(encode(dependencies)) > 8000:
            compact = []
            for node in dependencies:
                rid = node["id"]
                if rid in direct:
                    compact.append(node)
                else:
                    key = f"dependency/{rid}"
                    sections[key] = node
                    compact.append({"id": rid, "name": node["name"], "read_context": key})
            evidence["dependency_context"] = compact
        processes = evidence.get("processes", {})
        if len(encode(processes)) > 6000:
            local = [current, *evidence.get("ancestor_context", []),
                     *(node for node in dependencies if node["id"] in direct)]
            keep = {pid for node in local for pid in node.get("processes", [])}
            evidence["processes"] = dict(processes)
            for pid, row in processes.items():
                if pid not in keep:
                    key = f"process/{pid}"
                    sections[key] = row
                    evidence["processes"][pid] = {"name": row.get("name"), "read_context": key}
    matrix = task.get("authorization_matrix", {})
    policies = matrix.get("related_resource_policies", [])
    if len(policies) > 10 and all(isinstance(row, dict) and row.keys() == policies[0].keys() for row in policies):
        columns = list(policies[0])
        task["authorization_matrix"] = {**matrix, "related_resource_policies": {
            "columns": columns, "rows": [[row[c] for c in columns] for row in policies]}}
    return task


class BackendTestGenerationAgent(BaseAgent):
    compact_history = True

    def __init__(self, output, schema, requirement_id, checks, *, model, links=None, route_locations=None):
        super().__init__(model=model)
        self.links = links
        self.requirement_id = requirement_id
        self.examples = []
        self.sections = {}
        self.route_locations = route_locations or {}
        self._contract_snapshot = None
        self.output = output
        self.schema = schema
        self.checks = checks
        key = hashlib.sha256(requirement_id.encode()).hexdigest()[:20]
        self.directory = f"backend/tests/contracts/{key}"
        # Materialize the current host helper for projects initialized before this change.
        target = output / SUPPORT_PATH
        source = SUPPORT.read_bytes()
        if not target.is_file() or target.read_bytes() != source:
            save_bytes(target, source)
        self.submission = None
        self.diagnostics = None

    def build_system_prompt(self):
        return PROMPT

    def request_messages(self, definitions):
        self.workspace.restrict(definitions)
        messages = super().request_messages(definitions)
        # A large business contract must fit intact, with room for a full test edit and diagnostics.
        return bounded_history(messages, definitions, self.files, self.sections,
                               limit=256_000, min_history=112_000)

    def start(self, input):
        messages = super().start(input)
        self.workspace.bind(self.tools)
        return messages

    def build_user_prompt(self, task):
        self.workspace = WorkspaceFocus(self.files)
        suite_examples(self.files, task.get("prior_suites", ()))
        tables = [f"backend/src/db/tables/{name}.sql" for name in task["database_entities"]]
        paths = self.files.available_paths
        existing = sorted(path for path in paths if path.startswith(self.directory + "/"))
        seeds = [f"backend/src/db/seeds/{name}.sql" for name in task["database_entities"]]
        self.workspace.related.update([*existing, *tables, *seeds])
        suites = [path for path in existing if path.endswith(".test.ts")]
        options = re.search(r"interface RequestOptions \{[^{}]*\}", SUPPORT.read_text(encoding="utf-8"))
        if options:
            task = {**task, "request_options": " ".join(options[0].split())}
        else:
            tables.insert(0, SUPPORT_PATH)
        sources = inline_sources(self.files, [*tables, *suites], field="supplied_sources",
                                 limit=8000 if options else 14000)
        sources.update(inline_sources(self.files, seeds, field="supplied_sources", limit=1600))
        return {"requirement": task["requirement"], **task, "supplied_sources": sources, "test_directory_files": existing,
                "relevant_seed_files": [path for path in seeds if path in paths and path not in sources]}

    def build_tools(self):
        examples = {path for row in self.examples for path in row["files"]}
        files = FileTools(self.output, [self.directory, "backend/src"], stage="backend_tests",
                          files={SUPPORT_PATH, HELPERS_PATH, *examples},
                          allow_write=lambda path: (
                              Path(path).parent.as_posix() == self.directory
                              and bool(re.fullmatch(r"[\w.-]+(?<!\.d)\.ts", Path(path).name))), discovery=True)
        self.files = files
        tools = create_file_tools_for_agent(files).get_agent_tools(["read_file", "edit_file", "list_files", "search_files"])
        tools.append(context_tool(partial(read_section, self.sections)))
        if self.links:
            tools.extend(self.links.tools(self.requirement_id, allow_updates=False))
        tools.append(AgentTool("finish_tests", "Submit all runnable .test.ts files for this requirement.", {
            "type": "object", "properties": {
                "files": {"type": "array", "items": {"type": "string"}},
            },
            "required": ["files"], "additionalProperties": False,
        }, self.finish))
        return tools

    def finish(self, files):
        if (not isinstance(files, list) or not files or any(not isinstance(path, str) for path in files)
                or len(files) != len(set(files))):
            raise ValueError("Submit a nonempty list of distinct test paths")
        for path in files:
            if not self.files.can_write(path) or not path.endswith(".test.ts") or not self.files.path(path).is_file():
                raise ValueError(f"Expected an existing .test.ts file directly under {self.directory}: {path}")
        result = self.checks.typecheck(files, include_source=False)
        self.diagnostics = result["output"][-8000:]
        if result["returncode"]:
            return {"status": "NEEDS_REPAIR", "diagnostics": self.diagnostics}
        self.submission = sorted(files)
        return {"status": "READY", "files": self.submission}

    def run(self, requirement, primitives, accounts, *, attempts, max_turns, feedback=None, prior=None):
        apis = api_primitives(primitives)
        seen = set()
        for api in apis:
            signature = api.get("signature", "").split()
            if (len(signature) != 2 or not re.fullmatch(r"[A-Z]+", signature[0])
                    or not re.fullmatch(r"/(?!/)[^\s\\#]*", signature[1]) or api["id"] in seen):
                raise ValueError(f"Invalid or duplicate HTTP signature for {api.get('id')}")
            seen.add(api["id"])
        repair = {"latest_host_feedback": feedback or {"type": "resubmit_tests"},
                  "instruction": "Preserve every valid failing assertion. For a proven test defect record the old "
                                 "expectation and source evidence for the correction in a test comment. "
                                 "Never relax expectations to match a failing implementation. Resubmit."}
        snapshot_key = canonical_contract(apis)
        if self.messages:
            if self._contract_snapshot != snapshot_key:
                repair["accepted_api_primitives"] = apis
            self.messages.append({"role": "user", "content": json.dumps(repair, ensure_ascii=False, separators=(",", ":"))})
        else:
            entity_names = {symbol.split(".", 1)[0] for p in primitives for symbol in fields(p)}
            entity_names.update(symbol.split(".", 1)[0]
                                for mode in ("read", "write")
                                for symbol in requirement.get("db_obligation", {}).get(mode, []))
            entity_names.update({"user", "user_session", "user_role", "record_access", "unit"})
            authentication = contract(self.output)
            self.examples = shared_suites(prior or {}, self.requirement_id, apis)
            self.start({**(repair if feedback else {}),
                        "existing_route_locations": self.route_locations,
                        "support_helpers": helper_index(self.output), "prior_suites": self.examples,
                        "requirement": author_evidence(requirement, self.sections),
                        "accepted_api_primitives": apis, "test_directory": self.directory,
                        **schema_context("database_entities", {
                            name: self.schema["entities"][name] for name in sorted(entity_names)
                            if name in self.schema["entities"]}),
                        "source_accounts": [{"username": item["username"], "unit": item.get("unit")}
                                            for item in accounts["source"]],
                        "bootstrap_account_available": bool(accounts.get("bootstrap")),
                        "authentication": {key: authentication[key] for key in ("enabled", "api", "response")
                                           if key in authentication}})
        self._contract_snapshot = snapshot_key
        self.submission = self.diagnostics = None
        snapshot = {path: self.files.path(path).read_bytes() for path in source_paths(self.output, self.directory)
                    if self.files.can_write(path)}
        self.files.changed_paths.clear()
        self.workspace.reset()
        accepted = False
        submitted = 0
        try:
            for _ in range(max_turns if attempts > 0 else 0):
                version = self.workspace.version
                message = self.step()
                results = self.execute_tools(message, design_completion_tool="finish_tests")
                if version == self.workspace.version:
                    self.workspace.quiet += 1
                submitted += sum(call.function.name == "finish_tests" for call in message.tool_calls or [])
                if self.submission is not None:
                    contracts = {}
                    for api in apis:
                        method, path = api["signature"].split()
                        contracts[api["id"]] = {"method": method, "path": path, "response": api["response"]}
                    save_json(self.output / self.directory / "contract.json", {
                        "apis": contracts, "files": [Path(path).name for path in self.submission],
                    })
                    accepted = True
                    return {"status": "READY", "attempts": submitted, "files": self.submission,
                            "cases": [{"id": api["id"], "signature": api["signature"]} for api in apis],
                            "api_contracts": apis}
                if submitted >= attempts:
                    break
                if not results:
                    self.messages.append({"role": "user", "content": "Use file tools and submit with finish_tests."})
        finally:
            if not accepted:
                for path in self.files.changed_paths:
                    target = self.files.path(path)
                    if path in snapshot:
                        save_bytes(target, snapshot[path])
                    else:
                        target.unlink(missing_ok=True)
                        self.files.available_paths.discard(path)
                        self.files.files.discard(path)
                self.files.read_excerpts.clear()
                self.messages.append({"role": "user", "content": "The host reverted unsubmitted test edits."})
        return {"status": "FAILED", "attempts": submitted, "files": [], "diagnostics": self.diagnostics}
