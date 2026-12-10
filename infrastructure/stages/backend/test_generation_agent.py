"""Generate the request fixtures and response assertions for each API primitive."""

import hashlib
import json
from pathlib import Path
import re
from tempfile import NamedTemporaryFile

from infrastructure.shared.agent import BaseAgent
from infrastructure.shared.models.text import ModelProtocolError
from infrastructure.shared.project.authentication import contract
from infrastructure.stages.backend.primitive_links import fields
from infrastructure.utils.files import save_text


PROMPT = """
Write positive HTTP contract cases before application implementation. Use the requirement, API
request/response and pre/postconditions, source data and canonical database schema. Return
{"cases": {"<API primitive ID>": {"status": 200, "setup": "...", "verify": "..."}}}.
Include one case per supplied API ID. Use the exact expected success status, or a redirect
status explicitly expected by the contract.
setup is a TypeScript async function body with access to database, baseURL and account(username?).
Return an object with any of params (string/number path values), query (string/number/boolean or
arrays of these values), headers, body (JSON), rawBody (e.g. FormData), and session (HttpSession).
Use params for every named path placeholder. The host sends the actual request using the primitive's
method and full path, after setup. For authenticated calls, obtain a valid session with
loginSession(baseURL, account("source username")) or supply the contract's actual auth headers.
If the test targets login, send credentials in body; do not log in as setup for that same action.
account() selects the configured bootstrap account if available. For source accounts use only the
supplied username; the password is resolved at runtime. For data-dependent calls use a seeded
record or arrange the minimal valid Given through the temporary database with the supplied helpers.
Fixture business values must agree with the source. Keep each case independent; use distinct
fixture identifiers and never rely on rows or sessions produced by a different case. For a
prerequisite API that might be implemented later, prepare the corresponding Given in the disposable DB.
Do not import modules, access other files/databases, start a process, mock the application, reset or
replace the database, or request external origins. You may use insertGiven, findGiven, ensureGiven,
ownGiven, fixturePasswordHash, loginSession and sessionIdentity directly.
verify is a TypeScript async function body with access to response (Response), database and request
(the options returned by setup). Use assert (node:assert/strict) and readResponse(response) where
appropriate to assert concrete response fields, media type, text or required values. For bodyless
success, verify can be empty; the host always checks status. Do not assume a JSON response for
downloads or redirects. Do not echo authorization secrets or add credentials to the suite source.
A non-2xx status cannot stand in for a valid session, a valid fixture or a successful business call.
"""


# These cases use the existing HTTP helpers, but connect to the snapshot without resetting it.
HARNESS = """
import assert from "node:assert/strict";
import { test } from "node:test";
import { scryptSync } from "node:crypto";
import Database from "better-sqlite3";
import {
  ensureGiven, findGiven, insertGiven, ownGiven, loginSession, readResponse, sessionIdentity,
  type HttpSession, type TestAccount,
} from "../support/helpers.js";

type QueryValue = string | number | boolean;
interface RequestSetup {
  params?: Record<string, string | number>;
  query?: Record<string, QueryValue | QueryValue[]>;
  headers?: Record<string, string>;
  body?: unknown;
  rawBody?: BodyInit;
  session?: HttpSession;
}

function account(username?: string): TestAccount {
  const credentials = JSON.parse(process.env.ARC_API_ACCOUNTS ?? "{}") as {
    bootstrap?: TestAccount; source?: TestAccount[];
  };
  const selected = username ? credentials.source?.find(item => item.username === username)
    : credentials.bootstrap;
  assert.ok(selected, "No test credentials for " + (username ?? "the configured bootstrap account"));
  return selected;
}

function fixturePasswordHash(password: string) {
  const salt = "00112233445566778899aabbccddeeff";
  return `scrypt$${salt}$${scryptSync(password, Buffer.from(salt, "hex"), 64).toString("hex")}`;
}

async function send(baseURL: string, method: string, signaturePath: string, options: RequestSetup) {
  const [pathname, ...query] = signaturePath.split("?");
  const resolved = pathname.replace(/\\{([\\w-]+)\\}|:([\\w-]+)/g, (_match, brace, colon) => {
    const param = options.params?.[brace ?? colon];
    assert.ok(param !== undefined && !["", ".", ".."].includes(String(param)),
      "Missing or invalid path parameter " + (brace ?? colon));
    return encodeURIComponent(param);
  });
  const url = new URL(resolved + (query.length ? "?" + query.join("?") : ""), baseURL);
  assert.equal(url.origin, new URL(baseURL).origin);
  for (const [key, values] of Object.entries(options.query ?? {})) {
    if (url.searchParams.get(key)) continue; // Literal values belong to the signature.
    url.searchParams.delete(key);
    for (const value of Array.isArray(values) ? values : [values]) url.searchParams.append(key, String(value));
  }
  const headers = new Headers(options.headers);
  if (options.session) {
    headers.set("Cookie", options.session.cookie);
    if (options.session.csrfToken) headers.set("X-CSRF-Token", options.session.csrfToken);
  }
  let body = options.rawBody;
  if (options.body !== undefined) {
    assert.equal(body, undefined, "Use either body or rawBody");
    if (!headers.has("content-type")) headers.set("content-type", "application/json");
    body = JSON.stringify(options.body);
  }
  return fetch(url, { method, headers, body, redirect: "manual", signal: AbortSignal.timeout(15000) });
}
"""

CASE = """
test({title}, async t => {{
  const filename = process.env.ARC_API_DB_FILE;
  const baseURL = process.env.ARC_API_BASE_URL;
  assert.ok(filename && baseURL, "Run this suite with the compiler HTTP test runner");
  const database = new Database(filename, {{ fileMustExist: true }});
  t.after(() => database.close());
  database.pragma("foreign_keys = ON");
  const setup = async (): Promise<RequestSetup> => {{
{setup}
  }};
  const request = await setup();
  const response = await send(baseURL, {method}, {path}, request);
  if (response.status !== {status}) {{
    assert.equal(response.status, {status},
      `HTTP response ${{response.status}}: ${{(await response.text()).slice(0, 500)}}`);
  }}
{verify}
}});
"""


def api_primitives(primitives):
    return [primitive for primitive in primitives if primitive["type"] == "api"]


def test_title(api):
    return f'{api["id"]}: {" ".join(api["signature"].split())}'


class BackendTestGenerationAgent(BaseAgent):
    """Propose just the editable parts of the host-owned HTTP cases."""

    def __init__(self, output, schema, *, model):
        super().__init__(model=model)
        self.output = output
        self.schema = schema

    def run(self, requirement_id, requirement, primitives, accounts, checks, *, attempts, feedback=None):
        apis = api_primitives(primitives)
        if not apis:
            return {"status": "NO_APIS", "attempts": 0, "files": []}
        contracts = {}
        for api in apis:
            signature = api["signature"].split()
            if (len(signature) != 2 or not re.fullmatch(r"[A-Z]+", signature[0])
                    or not re.fullmatch(r"/(?!/)[^\\#]*", signature[1])):
                raise ValueError(f'{api["id"]}: invalid HTTP signature {api["signature"]!r}')
            if api["id"] in contracts:
                raise ValueError(f'Duplicate API primitive ID {api["id"]}')
            contracts[api["id"]] = signature
        entity_names = {symbol.split(".", 1)[0] for p in primitives for symbol in fields(p)}
        entity_names.update(name for name in self.schema["entities"] if
                            name in {"user", "user_session", "user_role", "record_access", "unit"})
        authentication = contract(self.output)
        payload = {
            "requirement": requirement,
            "api_primitives": apis,
            "database_entities": {name: self.schema["entities"][name] for name in sorted(entity_names)
                                  if name in self.schema["entities"]},
            "source_accounts": [{"username": item["username"], "unit": item.get("unit")}
                                for item in accounts["source"]],
            "bootstrap_account_available": bool(accounts.get("bootstrap")),
            "authentication": {key: authentication[key] for key in ("enabled", "api", "response")
                               if key in authentication},
        }
        key = hashlib.sha256(requirement_id.encode()).hexdigest()[:20]
        relative = f"backend/tests/contracts/{key}.test.ts"
        target = self.output / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        for attempt in range(1, attempts + 1):
            try:
                proposal = self.model.generate_json(PROMPT, {**payload, "feedback": feedback})
                source = self.render(apis, contracts, proposal)
            except (ModelProtocolError, ValueError) as error:
                feedback = str(error)
                continue
            with NamedTemporaryFile(dir=target.parent, prefix=f".{key}-", suffix=".ts", delete=False) as file:
                candidate = Path(file.name)
            try:
                save_text(candidate, source)
                result = checks.typecheck([candidate.relative_to(self.output).as_posix()], include_source=False)
                if result["returncode"] == 0:
                    candidate.replace(target)
            finally:
                candidate.unlink(missing_ok=True)
            if result["returncode"] == 0:
                return {"status": "READY", "attempts": attempt, "files": [relative],
                        "cases": [{"id": api["id"], "signature": api["signature"],
                                   "title": test_title(api)} for api in apis]}
            feedback = {"diagnostics": result["output"][-8000:], "previous_proposal": proposal}
        return {"status": "FAILED", "attempts": attempts, "files": [], "diagnostics": feedback}

    @staticmethod
    def render(apis, contracts, proposal):
        cases = proposal.get("cases") if isinstance(proposal, dict) else None
        if not isinstance(cases, dict) or set(cases) != set(contracts):
            raise ValueError(f"Provide exactly one case for each API ID: {', '.join(contracts)}")
        source = [HARNESS]
        for api in apis:
            primitive_id = api["id"]
            case = cases[primitive_id]
            if (not isinstance(case, dict) or set(case) != {"status", "setup", "verify"}
                    or type(case["status"]) is not int
                    or not 200 <= case["status"] < 400
                    or not isinstance(case["setup"], str) or not case["setup"].strip()
                    or not isinstance(case["verify"], str)):
                raise ValueError(f"{primitive_id}: supply a success status and setup/verify TypeScript bodies")
            method, path = contracts[primitive_id]
            if method != "HEAD" and case["status"] not in (204, 205, 304) and not case["verify"].strip():
                raise ValueError(f"{primitive_id}: supply a response assertion in verify")
            source.append(CASE.format(title=json.dumps(test_title(api), ensure_ascii=False),
                method=json.dumps(method), path=json.dumps(path),
                status=case["status"], setup=case["setup"], verify=case["verify"]))
        return "".join(source)
