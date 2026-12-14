"""Author and repair requirement-owned HTTP suites through one native-tool conversation."""

import hashlib
import json
from pathlib import Path
import re

from infrastructure.stages.obligations import BACKEND_RULES, schema_context
from infrastructure.shared.agent import AgentTool, BaseAgent
from infrastructure.shared.agent.context import inline_sources
from infrastructure.shared.agent.files import source_paths
from infrastructure.shared.agent.tools import FileTools
from infrastructure.shared.project.authentication import contract
from infrastructure.shared.tools import create_file_tools_for_agent
from infrastructure.stages.backend.primitive_links import CONTRACT_FIELDS, ROUTE_RULES, check_host_route, fields, route
from infrastructure.utils.files import save_bytes, save_json


PROMPT = BACKEND_RULES + """
Author complete TypeScript node:test files in test_directory. Choose the filenames, test count,
scenario grouping, fixtures and assertions. Cover each accepted API primitive with at least one
successful real HTTP call. Use the requirement's Given/When/Then, pre/postconditions, input/output
schemas and canonical database facts to choose valid inputs and independently expected outcomes.
Use support_helpers directly for fixtures, session setup and response checks. Read prior_suites
examples only for unfamiliar shared API patterns. Their case titles describe the suite as a whole.
For large files a path alone returns a preview and selected line_index. Read needed setup,
assertions and helper definitions by explicit start_line and end_line in the same response.
Never import another suite or count its coverage toward this requirement. Preserve distinct scenario
assertions for shared API IDs. For documented input boundaries, authorization scope,
and rejected mutations assert the exact outcome and absence of unwanted writes.
After successful mutations verify persisted state through a fresh read where observable.

Import createContractTest from ../../support/contract.js in a direct child of test_directory
(adjust the relative import only if needed). In each test, call createContractTest(t, import.meta.url).
Its request(apiId, {status, params?, query?, headers?, body?, rawBody?, session?}) sends the real
request using the primitive's method and path, checks status and validates successful JSON responses
against the accepted response schema. Reuse those assertions. For read-only or rejected requests
compare a scoped, ordered DB snapshot before and after with assert.deepStrictEqual. For inserts
compare findGiven with independent expected values. request returns {response, body}, body is unknown.
Choose the expected status from the contract and narrow body as needed for business assertions.
Use the returned response for text, headers, redirects or downloads. Assert business values and
side effects using observed data and the requirement. Never derive expectations from the actual
response, weaken assertions to match implementation, or double-cast through unknown.

The context provides database (the disposable snapshot only), baseURL and account(username?).
fixturePasswordHash is exported alongside createContractTest for password-based Given records.
Use the read-only helpers.ts for fixtures and session helpers. When using loginSession, first check
that its protocol matches the supplied auth contract. Use account() only for available source or
bootstrap accounts. Without one, create isolated Given identities via the designed registration API
or matching schema fixtures. Follow the actual login/session primitives, including their identifiers.
authentication.enabled indicates the starter only. Disabled does not rule out application login.
Keep fixtures independent and avoid relying on a separate test's changes. Do not import implementation,
reset the database, contact external origins, spawn processes, mock responses, or embed credentials.

Use supplied_sources for the actual test harness and table definitions. test_directory_files
lists existing suite files at task start. An empty list means create the first suite directly.
When revisiting a suite, read any missing test sources before editing. Preserve valid
assertions and scenarios, adapting only what the accepted contract or evidence requires.
support_helpers gives actual signatures from backend/tests/support/helpers.ts. Use these
without rediscovery. Read relevant_seed_files only for missing fixture facts.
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
    "sessionRequest": "send an authenticated request with session cookies and CSRF",
    "insertGiven": "insert a new fixture",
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
    # The session helper splits its parameter list across lines.
    for line in re.sub(r",\n[ \t]+", ", ", source).splitlines():
        match = re.match(r"export (?:async )?function (\w+)", line)
        if match and match[1] in HELPER_PURPOSES and line.endswith(" {"):
            signatures[line.removeprefix("export ").removesuffix(" {")] = HELPER_PURPOSES[match[1]]
    return signatures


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


class BackendTestGenerationAgent(BaseAgent):
    compact_history = True

    def __init__(self, output, schema, requirement_id, checks, *, model, links=None, recover_design=False):
        super().__init__(model=model)
        self.links = links
        self.recover_design = recover_design
        self.requirement_id = requirement_id
        self.apis = []
        self.examples = []
        self.no_api_reason = None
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
        return PROMPT + (ROUTE_RULES + """
The requirement's backend design is unavailable. Establish its HTTP contract from the source
requirement and scenarios while authoring tests. Inspect existing routes with search_backend_primitives
and source files to reuse existing IDs, paths and contracts. Pass the complete api_contracts array to
finish_tests with each API's id, signature (METHOD /path), request and response JSON schemas,
precondition and postcondition. These contracts will constrain the implementation and its frontend.
A partial rejected design is diagnostic evidence. Preserve accepted external contracts. Tests must
exercise these real HTTP boundaries and business assertions using createContractTest.
For a requirement with no HTTP behavior, submit api_contracts=[], files=[] and a
source-backed no_api_reason. Do not invent an API solely to make a frontend-only requirement testable.
""" if self.recover_design else "")

    def build_user_prompt(self, task):
        tables = [f"backend/src/db/tables/{name}.sql" for name in task["database_entities"]]
        paths = self.files.available_paths
        existing = sorted(path for path in paths if path.startswith(self.directory + "/"))
        seeds = [f"backend/src/db/seeds/{name}.sql" for name in task["database_entities"]]
        suites = [path for path in existing if path.endswith(".test.ts")]
        sources = inline_sources(self.files, [SUPPORT_PATH, *tables, *suites], field="supplied_sources", limit=14000)
        return {"supplied_sources": sources, **task, "test_directory_files": existing,
                "relevant_seed_files": [path for path in seeds if path in paths]}

    def build_tools(self):
        examples = {path for row in self.examples for path in row["files"]}
        files = FileTools(self.output, [self.directory, "backend/src"], stage="backend_tests",
                          files={SUPPORT_PATH, HELPERS_PATH, *examples},
                          allow_write=lambda path: (
                              Path(path).parent.as_posix() == self.directory
                              and bool(re.fullmatch(r"[\w.-]+(?<!\.d)\.ts", Path(path).name))), discovery=True)
        self.files = files
        tools = create_file_tools_for_agent(files).get_agent_tools(["read_file", "edit_file", "list_files", "search_files"])
        if self.links:
            tools.extend(self.links.tools(self.requirement_id, allow_updates=False))
        tools.append(AgentTool("finish_tests", "Submit all runnable .test.ts files for this requirement.", {
            "type": "object", "properties": {
                "files": {"type": "array", "items": {"type": "string"}},
                **({"api_contracts": {"type": "array", "items": {"type": "object", "properties": {
                        "id": {"type": "string"}, "signature": {"type": "string"},
                        "request": {"type": "object"}, "response": {"type": "object"},
                        "precondition": {"type": "string"}, "postcondition": {"type": "string"}},
                        "required": ["id", "signature", "request", "response", "precondition", "postcondition"]},
                     "description": "Complete HTTP contracts established from the requirement when design is unavailable."},
                    "no_api_reason": {"type": "string", "description": "Source-backed reason for a frontend-only requirement."}}
                   if self.recover_design else {}),
            },
            "required": ["files"], "additionalProperties": False,
        }, self.finish))
        return tools

    def finish(self, files, api_contracts=None, no_api_reason=None):
        if self.recover_design:
            if api_contracts == [] and files == [] and isinstance(no_api_reason, str) and no_api_reason.strip():
                self.apis = []
                self.no_api_reason = no_api_reason
                self.submission = []
                return {"status": "READY", "files": [], "no_api_reason": no_api_reason}
            if not isinstance(api_contracts, list) or not api_contracts:
                raise ValueError("Supply the complete api_contracts array alongside the runnable tests")
            apis = []
            seen = set()
            routes = set()
            for item in api_contracts:
                if not isinstance(item, dict):
                    raise ValueError("Each API contract must be an object")
                for key in ("id", "signature", "precondition", "postcondition"):
                    if not isinstance(item.get(key), str) or not item[key].strip():
                        raise ValueError(f"API contract needs a nonempty {key}")
                if not re.fullmatch(r"(?:GET|POST|PUT|PATCH|DELETE|HEAD|OPTIONS) /(?!/)[^\s\\#]*", item["signature"]):
                    raise ValueError("signature must be METHOD /path")
                check_host_route(item["signature"])
                if item["signature"] in routes or item["id"] in seen or not all(isinstance(item.get(key), dict) for key in ("request", "response")):
                    raise ValueError("Contracts need distinct IDs and request/response JSON schema objects")
                seen.add(item["id"])
                routes.add(item["signature"])
                api = {key: item[key] for key in ("id", "signature", "request", "response", "precondition", "postcondition")}
                api.update(type="api", obligation_status="UNKNOWN")
                for row in self.links.recall_records() if self.links else []:
                    existing = row["primitive"]
                    if row["requirement_id"] == self.requirement_id or existing.get("type") != "api":
                        continue
                    if existing["id"] == api["id"] or route(existing) == route(api):
                        if existing["id"] != api["id"] or route(existing) != route(api) or any(
                                existing.get(key) != api.get(key) for key in ("request", "response")):
                            raise ValueError(f"Reuse the accepted contract {row['requirement_id']}/{existing['id']}")
                        api = dict(existing)
                apis.append(api)
            self.apis = apis
        elif api_contracts is not None:
            raise ValueError("Accepted API contracts are read-only during test repair")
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
        self.apis = apis
        seen = set()
        for api in apis:
            signature = api.get("signature", "").split()
            if (len(signature) != 2 or not re.fullmatch(r"[A-Z]+", signature[0])
                    or not re.fullmatch(r"/(?!/)[^\s\\#]*", signature[1]) or api["id"] in seen):
                raise ValueError(f"Invalid or duplicate HTTP signature for {api.get('id')}")
            seen.add(api["id"])
        repair = {"latest_host_feedback": feedback or {"type": "api_contract_changed"},
                  "instruction": "Preserve every valid failing assertion. For a proven test defect record the old "
                                 "expectation and source evidence for the correction in a test comment. "
                                 "Never relax expectations to match a failing implementation. Resubmit."}
        if self.messages:
            message = {**repair, "accepted_api_primitives": apis}
            self.messages.append({"role": "user", "content": json.dumps(message, ensure_ascii=False, separators=(",", ":"))})
        else:
            entity_names = {symbol.split(".", 1)[0] for p in primitives for symbol in fields(p)}
            entity_names.update(symbol.split(".", 1)[0]
                                for mode in ("read", "write")
                                for symbol in requirement.get("db_obligation", {}).get(mode, []))
            entity_names.update({"user", "user_session", "user_role", "record_access", "unit"})
            authentication = contract(self.output)
            self.examples = shared_suites(prior or {}, self.requirement_id, apis)
            self.start({**(repair if feedback else {}),
                        "support_helpers": helper_index(self.output), "prior_suites": self.examples,
                        "requirement": requirement, "accepted_api_primitives": apis, "test_directory": self.directory,
                        **schema_context("database_entities", {
                            name: self.schema["entities"][name] for name in sorted(entity_names)
                            if name in self.schema["entities"]}),
                        "source_accounts": [{"username": item["username"], "unit": item.get("unit")}
                                            for item in accounts["source"]],
                        "bootstrap_account_available": bool(accounts.get("bootstrap")),
                        "authentication": {key: authentication[key] for key in ("enabled", "api", "response")
                                           if key in authentication}})
        self.submission = self.diagnostics = None
        self.no_api_reason = None
        snapshot = {path: self.files.path(path).read_bytes() for path in source_paths(self.output, self.directory)
                    if self.files.can_write(path)}
        self.files.changed_paths.clear()
        accepted = False
        submitted = 0
        try:
            for _ in range(max_turns if attempts > 0 else 0):
                message = self.step()
                results = self.execute_tools(message, design_completion_tool="finish_tests")
                submitted += sum(call.function.name == "finish_tests" for call in message.tool_calls or [])
                if self.submission is not None:
                    apis = self.apis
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
                            "api_contracts": apis, "no_api_reason": self.no_api_reason}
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
