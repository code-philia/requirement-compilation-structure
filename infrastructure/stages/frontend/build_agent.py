"""A leaf-local native agent: design, implementation and immutable source acceptance."""

from copy import deepcopy
import hashlib
import json
import os
import re

from infrastructure.shared.agent import BaseAgent, AgentTool, AgentLoopExhausted
from infrastructure.shared.agent.recovery import RequirementSkipped, VerificationBudgetExhausted
from infrastructure.shared.agent.feedback import compact_feedback, failure_signature
from infrastructure.shared.agent.files import editable_application_path
from infrastructure.shared.agent.native_files import native_file_definition, execute_native_file
from infrastructure.shared.agent.outlines import collect_outline
from infrastructure.shared.models.streaming import IncompleteModelStreamError
from infrastructure.stages.frontend.arco import IMPLEMENT_INSTRUCTIONS as ARCO_RULES
from infrastructure.stages.frontend.arco import COMPONENTS
from infrastructure.stages.frontend.outline import normalize_items, implementation_path, DESIGN_EXAMPLE
from infrastructure.stages.frontend.entry_diagnostics import diagnose_entries


STRINGS = {'type':'array','items':{'type':'string'}}
ENTRY_BINDING = {'type':'object','properties':{
    'kind':{'type':'string','enum':['route','page_action']},
    'ui_id':{'type':'string'}, 'target':{'type':'string'},
    'menu_id':{'type':'string','description':'Actual registered static menu ID when using appMenu; omit for custom/dynamic menus.'},
    'parameter_sources':{'type':'object','additionalProperties':{'type':'string'}},
    'view_parameters':{'type':'object','additionalProperties':{'type':'string'},
        'description':'Fixed query/tab/filter values that select the intended view, when applicable.'},
    'action_apis':{'type':'object','additionalProperties':STRINGS},
    'page_content':{'type':'string',
        'description':'For a menu/page, identify the actual rendered business component and its data or meaningful empty state.'},
    'behavior_evidence':{'type':'object','additionalProperties':{'type':'string'},
        'description':'After implementation, map exact action text to a short source trace: control/handler -> adapter or UI state -> visible outcome. Include the prerequisite or explicit commit point when relevant.'},
    'disposition':{'type':'string','enum':['frontend_unimplemented','missing_backend','insufficient_evidence']},
    'evidence':STRINGS},'additionalProperties':False}
READ_TOOLS = {'read_file','list_files','search_files','get_backend_apis','get_ui_design','retrieve_schema'}

RULES = '''Complete ONE leaf requirement in this SAME conversation, in order:
1. DESIGN: read the current requirement text/scenarios and related_backend_contracts first.
   Assume the completed backend provides all required server actions, ready to call.
   Map EVERY current requirement action to its real API or an explicitly UI-only action.
   Reuse accepted pages, shell and components. Call save_design with a SHORT description
   of pages/components, main actions/states, routes, API IDs and actual file locations.
   In notes record concise action -> API ID -> parameter source -> visible result lines.
   No component tree, trigger DSL or detailed UI contract. Then begin_implementation.
2. IMPLEMENT FIRST: inspect the supplied tests/helpers, then use edit_file for a complete
   initial version of real components, state, routing and HTTP integration. Reuse actual
   working owners. Implement first instead of running tests against absent pages.
3. ACCEPT AND REPAIR: finish_requirement runs matching EXISTING tests then publishes.
   A final pass regresses all supplied tests. run_tests diagnoses after implementation.
   Repair application code in this same conversation. No frontend tests are generated.

COMPONENT ORGANIZATION
App.tsx owns composition/routes, not every feature's markup, forms and business logic.
Split source-required pages into pages/<feature>/ or features/<feature>/; put substantial
tables, editor forms and dialogs into focused sibling component files. Reuse shared
shell/navigation/session, HTTP client, hooks and types from real existing owners.
Describe these file responsibilities in save_design before implementation. Extract when
responsibilities differ or reuse justifies it, not a mandatory file for every small JSX
fragment. Do not put the whole application into App.tsx or a giant component file; do not
create empty layers, a generated UI interpreter, or one file per button/trigger.
Keep original exports/callers and all accepted routes/behaviors working incrementally.

EVIDENCE AND REAL INTEGRATION
Source descriptions, scenarios, UI states and screenshot analysis are
authority. Preserve explicit names, labels, roles and source routes; unspecified details
are your choice. Screenshots illustrate appearance, not runtime rows or preset data.
module_context supplies parent IDs/names ONLY to identify the containing module and
navigation placement. Implement ALL actions in the current requirement's description.text
(or text description) AND scenarios, including actions absent from the supplied tests.
Do not delegate an action to a parent/sibling by assumption. Account for each action in
save_design and wire its real controls, state and existing API; a menu or placeholder is
not implementation. Preserve explicit source authorization and workflow constraints.
Follow task.database_design.reason for persistent, derived, external and UI-only
state. The backend is complete: frontend work integrates its existing capabilities.
Treat task.related_backend_contracts as the PRIMARY integration input for this leaf:
description/purpose, exact method/path, input params/query/body/headers, response envelope,
errors, preconditions and implementation locations. The source defines required behavior;
published backend contracts define HOW to request it. Do not infer HTTP contracts from
DB fields, obligation symbols, UI labels or API names. Do not invent frontend-only
response types and assume the server conforms. Parse its real response shape.
When typed_transport.enabled, JSON business requests use the shared callApi(apiId,
request) client. It infers request/response types by API ID from transport.generated.ts.
For GET/HEAD use params/query as needed and omit body, including empty objects.
Put calls and response-to-view mapping in focused frontend/src/api/<feature>.ts
adapters, reused by pages, dialogs and hooks. Components consume view data/actions;
do not write a second HTTP response type, cast through unknown/any, duplicate endpoints,
or use fetch/apiRequest<T> inside business components. In adapters map the exact response
envelope and distinguish option label, stable ID and submitted value. Model UI types
independently only after transport conversion. Login/session or non-JSON endpoints
may use the existing dedicated transport, also through an adapter. In older outputs
without typed_transport, centralize published API shapes and calls in the adapter.
The initial related set is a starting selection, not an exhaustive capability boundary.
For an unmapped action, inspect backend_inventory and batch selected get_backend_apis
IDs, including shared options/lookups, detail, permissions, workflow and refresh APIs.
Names or owners may differ from UI terminology; one API may serve multiple actions or
one action may require several APIs. A retrieval miss, absent same-name endpoint or
incomplete requirement association is NOT evidence that backend functionality is missing.
Read the named actual registrar/handler only to resolve a concrete remaining interface
fact, then implement; do not audit/redesign the entire backend or repeatedly search.
The read/write obligation describes server persistence;
it is not an HTTP payload or permission to access the database. Inspect actual
handlers only for a named missing fact. Never add an independent storage scheme
for a value the database plan assigns to the server or an external source. Derive authentication/registration, user types, permissions and
workflow behavior from the actual contracts and source. When template_auth.enabled, its provided
editable login/session reference is available; adapt its pages, routes and session interfaces to the
source and actual backend. It is not a fixed contract. Otherwise inspect actual auth URLs/session
bodies; do not assume an unavailable generic identity platform.
Treat the database and backend artifacts as completed and read-only. Default to solving
integration in frontend: correct method/path/parameters, session/CSRF, selected record
identity, response extraction, scope and refresh behavior. Do not declare a backend gap
just because the first request fails or an API is absent from the initial related set.
Only a concrete demonstrated contradiction in actual contracts/handlers or runtime
responses after targeted lookup warrants report_blocker with exact requirement, API,
request/response or source evidence. Existing recovery then skips this requirement and
restores its best checkpoint; never request backend redesign or change earlier stages.
Never simulate success, store domain truth in localStorage, mock requests, hardcode fixture
identities, recognize test data, or preload When/Then results into page/test state.

Implement the entire user event -> input/selected ID -> real HTTP -> response -> visible
state path for EVERY source action, not only actions asserted by tests. Include initial
list/detail/options loading, form submission, delete/approval/state transitions when
required, and mutation-success refresh/selection/dialog state. A rendered button, local
state change or success toast without the required HTTP effect is unfinished work.
Use actual row identity, parameterized routes and direct/reload/back navigation
as required. Browser cookies are browser-managed; never set Cookie or read HttpOnly tokens.
Use a shared client for actual CSRF/session/error conventions. Client permission controls
must match server behavior. Handle source-required loading/empty/error/denied, form
validation, workflow states and persistence after reload. Avoid stale async updates.
For workflow pages, use the backend-published workflow binding as the only source of
state transitions. Conditional branches follow the server decision, parallel branches
show fork/join progress, countersign requires every eligible approval, and any_sign
completes after one eligible approval. Approval, rejection, delegation and cancellation
are real API actions with returned participant and decision state when required by the
source; do not invent these actions for every workflow. Respect server rejection and
empty-participant behavior separately from all/any positive approval. Never count approvals
locally, advance status in component state, or use Arco Steps/Tag as an approval engine.
Choose ONE submission owner, e.g. Form.onSubmit. Do not post again in onClick or effects.
Maintain a per-operation pending flag; retries preserve actual protocol idempotency rules.
Do not add global request deduplication that suppresses legitimate separate operations.

BEHAVIOR REVIEW BEFORE FINISHING
Trace the successful path in the actual changed code before finish_requirement, even
if supplied tests only open the page. For a mutation, trace the control and handler,
validation success/error, selected ID and adapter call, then resulting visible state.
Opening a new/edit form loads options and defaults and leaves mutations to an explicit
user command, unless the source explicitly creates a persisted draft on entry.
Cancel leaves no unintended row. If a separate save succeeds before a follow-up
transition fails, keep its real ID and report the partial outcome so retry cannot
create another row. Render meaningful errors for failed loading and submission.
For each required selector, trace the initial/dependent load, authorized eligible
rows, actual response envelope, label and submitted value. Use the reviewed
business_prerequisites and supporting_business_prerequisites to identify the startup
data or earlier user action. Show a meaningful empty or failed state and the
source-supported way to obtain choices where
available. Do not invent values or bypass valid server guards.
Use persistent visible labels for distinct filters; group range inputs under their
field label and distinguish the endpoints. A placeholder or aria-label alone does
not identify a filter visually after input. Use one required marker from the form
library or shared label helper. Keep labels, validation, and accessible names aligned.
For a menu destination verify the actual business body renders, including real empty
states, required controls and initial data loading. For editor/detail actions keep
their owning menu highlighted without promoting the internal route to a separate menu.
Record page_content for implemented menu and page entries, naming the real component
and one source-required business section or meaningful empty state.
Record compact behavior_evidence for each listed server action after wiring. Cite the
actual handler/adapter and visible result, especially for required lookups, mutations
and transitions. Re-save the affected entry bindings with their existing route/API
fields. Source inspection and supplied test coverage are recorded separately.

SUPPLIED TESTS ARE READONLY
Source tests are copied byte-for-byte from input/tests. Their filenames (requirement IDs)
select acceptance, not generated SCN title patterns. Read task.source_test_paths and
source_test_root/support only for concrete observable requirements. Their actual imports,
helpers, login/menu flows, expectations and configuration are authoritative test inputs.
The runner starts the real local application on isolated ports with a new startup DB;
E2E_BASE_URL points at that local frontend. Source-defined setup/lifecycle stays unchanged.
Do not create, edit, skip, rewrite or weaken tests/helpers/config, add test-only code,
mock responses, inject When/Then outcomes, or change source seed data to trick assertions.
When no same-ID source test exists, implement the requirement and supporting shared
modules, then finish normally as GREEN. Do not generate substitutes or request test coverage.
Some supplied tests check only UI structure. Implement the full described business
behavior as well; passing those tests alone is not proof of every business scenario.
For a genuine test defect or demonstrated backend contradiction after targeted contract
lookup, report exact evidence; do not infer missing capability from a failing locator.

TOOLS AND PROGRESS
Read tools remain available throughout. Inspect enough evidence in one or two focused
batches, then act. Batch independent read/write calls in one response; execute verification
last. Reuse supplied startup/reference excerpts and cached results. Do not browse the whole
application or reread unchanged helpers. Repeated reads get soft progress reminders, not
hard discovery budgets. Only implementation verification/fix attempts have a budget
(default 10). Cached GREEN publication is free. Source tests are never regenerated.
Unchanged failed checks reuse diagnostics but count as retries. Repeated failures require
a different evidence-based strategy or report_blocker, not another identical check.
edit_file requires path/operation/new_content; create ONLY for absent files, otherwise
replace with unique exact old_content or append/prepend. No rename/new_path or wrappers.
All test paths are readonly. Successful tool calls remain
saved if another batch call fails: resend only the failed call with smaller valid JSON.
save_design updates small metadata during implementation when actual file/API choices
change; do not restart design or rewrite correct code merely for a metadata correction.
save_design example: {"items":{"page-example":{"purpose":"Source page actions",
"kind":"page","implementation_hint":"frontend/src/pages/ExamplePage.tsx","api_ids":[]}},
"uses":["page-example"],"notes":"Reuse shell/client; list -> <actual API ID> -> filters -> table rows; save -> <actual API ID> -> form values -> close dialog and reload list"}.
items keys and uses are UI IDs, not field names, Arco components or filenames.
implementation_hint contains ONE filename; put explanations in purpose/notes.
After format feedback correct only the named fields using the supplied example, not
another full redesign. Reads have no new hard budget; report a concrete blocker when
you cannot resolve a specified gap instead of repeating the same invalid proposal.

NAVIGATION AND ACCESSIBILITY
Use task.ui_work, assigned before backend implementation. Own each listed entry;
reuse an existing page, action or published API when appropriate. In save_design
entry_bindings, use the exact work ID and link it to the real UI ID and target
(route or owning page action). For dynamic routes describe parameter_sources.
Record fixed query/tab/filter selections in view_parameters when entries share a route.
For appMenu include its actual menu_id; for a dynamic menu identify the resolver in evidence.
Map each listed server action to actual API IDs in action_apis, including shared
APIs. Prefer the published action_capabilities links when selecting the API for a
specific reviewed action. The binding documents real code: do not substitute it for router or event
wiring. Call inspect_entries after wiring and fix concrete local findings before
finishing. Custom/dynamic registries may need source inspection; a static miss
alone does not establish a backend defect. For a demonstrated missing backend
capability or insufficient source evidence, record disposition and precise evidence.
Never treat a generic placeholder or hiding a required menu as implementation.
Backend menus describe role visibility and source intent, not application readiness.
For every enabled link resolve a concrete implemented route or action. Use resolveMenuPage
for dynamic page menus: stable ID bindings take precedence, and direct path lookup only
accepts an exact concrete registered route. A wildcard page, title-only shell, breadcrumb,
path display, or a menu API response must never count as business implementation.
When using the same page for several entries, bind the exact view (tab/filter/parameters)
and let that page load real data or show its real empty state. For a required entry that
still cannot be delivered, keep its specific disposition and evidence in the ownership
report. Show unavailable only for confirmed gaps. An inconclusive scan or search must
remain unverified; inspect the actual router or menu resolver before changing its
runtime behavior. A direct visit to a confirmed unimplemented path shows an explicit
unavailable/not-found state.
Use task.navigation as global navigation evidence and the actual shared runtime registry
(frontend/src/navigation.ts when supplied). Keep menus, routable pages and page actions
separate. Only source menu evidence or explicit requirement prose warrants a menu entry;
never convert the route list, API inventory, screenshots or feature tree into a menu.
Preserve menu IDs, labels, order and parent/child relationships. A route may be internal
(editor, details, workflow or frame) and entered only through a page action. Keep
dialogs/tabs/local actions in their owning page; add a route only for source-required
addressable pages. For an addressable action reuse routePath with the selected record ID
or the existing router's equivalent. Keep one shared route/menu owner and reuse it across
leaves; menus render their own entries, never loop over appRoutes for links.
When captures are absent, use explicit source prose and extend the shared registry only
for this requirement. Observed omission is not proof that a required menu is absent.
Do not seed empty pages or add links before a route has a real implementation. Preserve
source public entry and shell/frame rules.

NAVIGATION CONTROL WIRING
Use a real Link for simple page navigation. For Menu, Select, tabs or any widget
that emits key/value events, reuse bindMenuSelection from frontend/src/menu-selection.ts
to derive rendered keys, disabled state, selected key and click lookup from one list.
Render item.key and pass that same emitted key to selection.select; use selection.activeKey
for the selected UI key. Menu IDs identify controls and route IDs identify destinations.
Never render a route ID as a key and then look it up as a menu ID. Multiple menu
entries may legitimately share a route. Resolve targets before binding and surface
unavailable entries; keep one navigation owner per control and avoid nesting a link
and a competing click handler. Desktop/mobile controls reuse the same bindings.
When supplied tests exercise navigation, verify the click reaches the expected page.
Direct goto, menu text and a static route match are not evidence of working clicks.

SHELL AND EMBEDDED DOCUMENTS
Use navigation.frame_evidence_requirements and the global reference to identify the
source obligation. Only enable application frames when required; a normal modal/tab
stays local. The shell owner establishes shared frame modes and canonical paths in
navigation.ts before wiring shell/menu behavior. Leaf owners register their concrete
business components and reuse the same host configuration.
For a source query flag, configure a mode in frameModes ({queryKey, queryValue}) and
opt the real business/form routes into that mode through AppRoute.frameModes.
Use EmbeddedPageFrame from frame-routing.tsx with routeId, mode and real params to
build iframe URLs. Register a canonical route path including its source prefix once.
Never use the shell/home URL as iframe src, prepend the document prefix again, or
create an independent iframe router.
For backend-provided menus, bind stable menu IDs in navigation.ts menuTargets to
registered route IDs with optional params, search and frame mode. Call the shared
resolveMenuTarget helper in menu-target.ts; use its resolved href and pass its
routeId/mode/params/search to EmbeddedPageFrame for embedded targets. Record the
actual menu ID in entry_bindings even for this dynamic menu. Unknown or mismatched
bindings must show an unavailable entry and never open a frame from the raw menu URL.
Without iframe requirements the same resolver works for normal page navigation.
ApplicationRoot must keep embedded dispatch after session restore/auth and before
rendering the shell, even when adapting login or layout. EmbeddedDocument mounts only
the matched leaf page. Unknown/invalid frame URLs terminate locally without a shell
fallback. A form iframe may be launched from an embedded list; both must target
their own leaf routes and must never mount or reuse the shell as a page.
On older outputs lacking the helper, use the same pre-shell dispatch with their
actual session/router. Do not import absent files or rely on window.top alone:
an external host may legitimately embed the complete application.

Implement the real menu/link/dialog transitions expected by the existing source tests.
Source-required return destinations, reload and back/forward should work. Dialog-only
states need actual dialogs, not invented routes. Use actual source names and identities.
Reuse task.accessibility_reference; do not label both outer combobox and inner input
with the same name. Preserve prior shared helper imports/callers and cumulative behavior.
For large page expansion create focused new components and locally wire composition;
do not repeatedly submit rejected whole-file replacements. Never change tests to match
an inaccessible control or a disconnected page.

'''


class FrontendBuildAgent(BaseAgent):
    def __init__(self, plan, backend, schema, rid, files, gate, *,
            fingerprint, persist=None, on_phase=None, max_test_iterations=None, **options):
        super().__init__(**options)
        self.plan, self.backend, self.schema = deepcopy(plan), backend, schema
        self.initial_plan = deepcopy(plan)
        self.rid, self.files, self.gate = rid, files, gate
        self.fingerprint, self.persist = fingerprint, persist or (lambda plan:None)
        self.on_phase = on_phase or (lambda phase:None)
        self.logger.name = type(self).__name__+':'+rid
        self.phase, self.completed, self.blocker = 'design', None, None
        self.calls, self.read_batches, self.test_iterations = 0, 0, 0
        self.max_test_iterations = int(max_test_iterations if max_test_iterations is not None
            else os.getenv('FRONTEND_TEST_ITERATIONS','10'))
        if self.max_test_iterations < 1:
            raise ValueError('FRONTEND_TEST_ITERATIONS must be positive')
        self.revision, self.code_revision = 0, 0
        self.require_build = False
        self.last_check_state, self.last_test_result, self.last_feedback = None, None, None
        self.failure_counts, self.read_observations, self.contract_observations = {}, set(), {}
        self.stop_reason = None
        self.record_runnable = None

    def budget(self):
        return {'model_calls':self.calls,'read_batches':self.read_batches,
            'test_iterations':self.test_iterations,'test_iteration_limit':self.max_test_iterations}

    def build_system_prompt(self):
        from infrastructure.shared.project.authentication import POLICY
        return POLICY + '\n' + RULES + ARCO_RULES.replace(
            'Do not add API mutations during stage 08; stage 10 extends the same component handlers.',
            'During implementation wire actual API mutations into the same components; there is no later trigger stage.')

    def build_user_prompt(self, input):
        return {**input,'agent_budget':self.budget()}

    def build_tools(self):
        tools = [
            AgentTool('save_design','items maps stable UI IDs to records; uses contains those same IDs, not filenames or Arco names. implementation_hint is ONE filename without commentary. Example: {"items":{"page-example":{"purpose":"Source actions","implementation_hint":"frontend/src/pages/ExamplePage.tsx"}},"uses":["page-example"],"notes":"reuse shell"}. No JSX/tree/DSL.',
                {'type':'object','properties':{'items':{'type':'object','additionalProperties':{'type':'object',
                    'properties':{'purpose':{'type':'string'},'kind':{'type':'string'},'route':{'type':'string'},
                        'implementation_hint':{'type':'string','description':'ONE frontend/src/ filename, e.g. frontend/src/pages/ExamplePage.tsx. No (existing), explanations or multiple paths.'},'api_ids':STRINGS,'depends_on':STRINGS,'states':STRINGS},
                    'required':['purpose','implementation_hint'],'additionalProperties':False}},
                    'uses':STRINGS,'notes':{'type':'string','description':'Short action -> actual API ID(s) -> parameter source -> visible result mapping for every current text/scenario action. Mark genuinely UI-only actions. Reuse existing shell/client. No detailed contract.'},
                    'entry_bindings':{'type':'object','description':'Bindings keyed by task.ui_work ID. For action_apis use the exact server action text as key.',
                        'additionalProperties':ENTRY_BINDING}},'required':['items','uses','notes'],'additionalProperties':False},self.save_design),
            AgentTool('get_ui_design','Retrieve selected accepted/draft UI items in one batch; repeated unchanged items return references.',
                {'type':'object','properties':{'ids':STRINGS},'required':['ids'],'additionalProperties':False},self.get_ui_design),
            AgentTool('get_backend_apis','Batch IDs selected from backend_inventory for exact existing HTTP contracts, including shared APIs outside related_backend_contracts. Backend actions are assumed complete; an initial selection miss is not a capability gap.',
                {'type':'object','properties':{'ids':STRINGS},'required':['ids'],'additionalProperties':False},self.get_backend_apis),
            AgentTool('retrieve_schema','Read only named fixture tables missing from supplied schema.',
                {'type':'object','properties':{'names':STRINGS},'required':['names'],'additionalProperties':False},self.retrieve_schema),
            AgentTool('report_blocker','For a demonstrated contradiction after targeted API lookup, record exact contract/source or request/response evidence, skip this requirement and restore its best checkpoint. An initial retrieval miss alone is not a blocker.',
                {'type':'object','properties':{'reason':{'type':'string'},'evidence':STRINGS},
                    'required':['reason','evidence'],'additionalProperties':False},self.report_blocker)]
        for schema in self.files.schemas():
            name = schema['tool']
            if name not in {'read_file','list_files','search_files','edit_file'} or (name=='edit_file' and self.phase!='implementation'):
                continue
            description, parameters = native_file_definition(schema)
            def bind_file(selected):
                def invoke(**arguments):
                    if selected == 'edit_file' and '/tests/' in arguments.get('path',''):
                        raise ValueError('Supplied tests/support/config are readonly; repair application code')
                    return self.file_call(selected,arguments)
                return invoke
            tools.append(AgentTool(name,description,parameters,bind_file(name)))
        empty = {'type':'object','properties':{},'additionalProperties':False}
        if self.phase == 'design':
            tools += [AgentTool('begin_implementation','Finish lightweight design and implement an initial application version before running supplied tests.',empty,self.begin_implementation),
                AgentTool('skip_frontend','Exclude only source-backed non-browser behavior with NO supplied tests; cite evidence.',
                    {'type':'object','properties':{'reason':{'type':'string'},'source_refs':STRINGS},
                        'required':['reason','source_refs'],'additionalProperties':False},self.skip_frontend)]
        else:
            tools += [AgentTool('inspect_entries','Check current UI work bindings against source files, registered routes and published API IDs. Advisory; no test or repair budget consumed.',empty,self.inspect_entries),
                AgentTool('run_tests','After initial implementation, run the exact supplied tests and accepted regression. Tests are never editable.',empty,self.run_tests),
                AgentTool('finish_requirement','Accept the implementation using supplied readonly tests; reuse unchanged passing results.',empty,self.finish),
                AgentTool('require_dependency','Declare a necessary frontend npm library and semver; host installs before verification.',
                    {'type':'object','properties':{'name':{'type':'string'},'version':{'type':'string'},'reason':{'type':'string'}},
                        'required':['name','version','reason'],'additionalProperties':False},self.require_dependency)]
        return tools

    def save_design(self, items, uses, notes, entry_bindings=None):
        items = normalize_items(items,self.rid,self.files.output)
        provided = deepcopy(items)
        items, uses, notes = collect_outline({'items':items,'uses':uses,'notes':notes},self.rid)
        for identity,item in items.items():
            earlier = self.plan['items'].get(identity,{})
            if identity in provided and 'api_ids' not in provided[identity] and 'api_ids' in earlier:
                item['api_ids'] = earlier['api_ids']
            items[identity] = {**earlier,**item}
        for identity,item in items.items():
            path = item.get('implementation_hint','')
            if not isinstance(path,str) or not path.startswith('frontend/src/') or not editable_application_path(self.files.output,path):
                raise ValueError(identity+': choose an editable frontend/src/ implementation location')
            self.files.path(path)  # Validate path safety, independent of the current phase.
        inventory = {**self.plan['items'],**items}
        warnings, external = [], []
        def resolve(reference):
            if reference in inventory:
                return reference
            if reference in COMPONENTS:
                external.append({'reference':reference,'kind':'arco_component'})
                return None
            try:
                path,_ = implementation_path(reference,self.files.output)
                matches = [key for key,item in inventory.items() if item.get('implementation_hint')==path]
                if len(matches)==1:
                    warnings.append({'reference':reference,'resolved_ui_id':matches[0]})
                    return matches[0]
                external.append({'reference':path,'kind':'source_file'})
            except ValueError:
                warnings.append({'reference':reference,'unresolved':True,
                    'instruction':'Use an actual UI ID or define it; this remains an explicit coordination gap, not new business scope.'})
            return None
        uses = list(dict.fromkeys(value for reference in uses if (value:=resolve(reference)) is not None))
        for item in items.values():
            item['depends_on'] = list(dict.fromkeys(value for reference in item.get('depends_on',[]) if (value:=resolve(reference)) is not None))
        before = json.dumps(self.plan,sort_keys=True,ensure_ascii=False)
        self.plan['items'].update(items)
        self.plan['requirements'][self.rid] = uses
        if entry_bindings:
            owned = {entry['id'] for entry in self.task.get('ui_work', [])}
            if unknown := sorted(entry_bindings.keys() - owned):
                warnings.append({'unknown_work_ids':unknown, 'instruction':'Use exact IDs from task.ui_work.'})
            self.plan.setdefault('entry_bindings', {}).setdefault(self.rid, {}).update(
                {key:value for key,value in entry_bindings.items() if key in owned})
        self.plan['notes'][self.rid] = notes
        self.plan.setdefault('reference_diagnostics',{})[self.rid] = {'resolutions':warnings,'external_references':external}
        if before != json.dumps(self.plan,sort_keys=True,ensure_ascii=False):
            self.revision += 1
            self.completed = None
        self.persist(self.plan)
        return {'saved':list(items),'uses':uses,'reference_diagnostics':warnings,'external_references':external,
            'entry_binding_findings':self.entry_binding_findings(),
            'next_action':'Design is retained. Resolve source-relevant missing links as needed, then begin_implementation; do not resubmit unrelated records.'}

    def entry_binding_findings(self):
        bindings = self.plan.get('entry_bindings', {}).get(self.rid, {})
        findings = {}
        for entry in self.task.get('ui_work', []):
            identity = entry['id']
            mapping = bindings.get(identity, {}).get('action_apis', {})
            if missing := [action for action in entry.get('server_actions', []) if not mapping.get(action)]:
                findings[identity] = missing
        return findings

    def inspect_entries(self):
        return diagnose_entries(self.files.output, self.task.get('ui_work', []), self.plan, self.backend)

    def retained_records(self, kind, records):
        result = {}
        for identity,record in records.items():
            digest = hashlib.sha256(json.dumps(record,sort_keys=True,ensure_ascii=False).encode()).hexdigest()
            key = (kind,identity)
            result[identity] = ({'cached':True,'context_reference':'Earlier '+kind+'['+identity+']'}
                if self.contract_observations.get(key) == digest else deepcopy(record))
            self.contract_observations[key] = digest
        return result

    def get_ui_design(self, ids):
        return self.retained_records('get_ui_design',{key:self.plan['items'][key] for key in ids if key in self.plan['items']})

    def get_backend_apis(self, ids):
        records = {key:{k:v for k,v in self.backend['apis'][key].items() if k!='usage'}
            for key in ids if key in self.backend['apis']}
        return {'apis':self.retained_records('get_backend_apis',records),'missing':sorted(set(ids)-records.keys())}

    def retrieve_schema(self, names):
        supplied = self.task.get('provided_schema',{})
        return {'entities':{name:self.schema['entities'][name] for name in names if name in self.schema['entities'] and name not in supplied},
            'already_supplied':[name for name in names if name in supplied],
            'missing':[name for name in names if name not in self.schema['entities']]}

    def begin_implementation(self):
        if self.phase != 'design' or self.rid not in self.plan['requirements']:
            raise ValueError('Save the lightweight design first')
        self.phase = 'implementation'
        self.on_phase(self.phase)
        self.tools = {tool.name:tool for tool in self.build_tools()}
        return {'phase':self.phase,'source_test_paths':self.task['source_test_paths'],
            'entry_binding_findings':self.entry_binding_findings(),
            'next_action':'Implement every mapped action against the existing backend APIs: real request, exact response extraction and visible update. Use edit_file, then finish_requirement. Do not write tests.'}

    def file_call(self, name, arguments):
        result = execute_native_file(self.files,name,arguments)
        if name=='edit_file' and any(c['before']!=c['after'] for c in self.files.last_changes):
            self.code_revision += 1
            self.completed = None
        return result

    def require_dependency(self, name, version, reason):
        from infrastructure.utils.files import save_json
        if not re.fullmatch(r'(?:@[a-z0-9_.-]+/)?[a-z0-9_.-]+',name) or not re.fullmatch(r'[~^]?\d+\.\d+\.\d+(?:[-+][A-Za-z0-9.-]+)?',version) or not reason.strip():
            raise ValueError('Supply an npm library, explicit semver and source-based reason')
        path = self.files.output/'frontend/package.json'
        package = json.loads(path.read_text(encoding='utf-8-sig'))
        package.setdefault('dependencies',{})[name] = version
        save_json(path,package)
        self.pending_dependencies = True
        return {'dependency':name,'version':version,'note':'Host installs before verification.'}

    def report_blocker(self, reason, evidence):
        if not reason.strip() or not evidence:
            raise ValueError('Supply a precise blocker with observed source/endpoint/error evidence')
        self.blocker = {'reason':reason,'evidence':evidence}
        return {'status':'SKIPPED','blocker':self.blocker}

    def skip_frontend(self, reason, source_refs):
        if not reason.strip() or not source_refs:
            raise ValueError('Explain and cite why no source browser behavior belongs to this leaf')
        if self.task.get('source_test_paths'):
            raise ValueError('This requirement has supplied browser tests and cannot be skipped')
        if self.task.get('ui_work'):
            raise ValueError('This leaf owns source UI work. Implement its entries or record a concrete blocker with evidence.')
        self.plan = deepcopy(self.initial_plan)
        self.plan['requirements'][self.rid] = []
        self.plan['notes'][self.rid] = reason
        self.persist(self.plan)
        self.completed = {'status':'NO_UI','error':reason,'source_refs':source_refs}
        return self.completed

    @staticmethod
    def verification_feedback(result):
        result = dict(result)
        if 'checks' in result:
            result['checks'] = {kind:({key:value for key,value in check.items() if key in
                {'returncode','passed','failed','skipped','flaky','reused_unchanged_sources'}}
                if isinstance(check,dict) and check.get('returncode')==0 else compact_feedback(check))
                for kind,check in result['checks'].items()}
        return result

    def failed(self, feedback):
        self.last_feedback = compact_feedback(feedback)
        def normalize(value):
            if isinstance(value,dict):
                return {key:normalize(child) for key,child in value.items()}
            if isinstance(value,list):
                return [normalize(child) for child in value]
            if isinstance(value,str):
                value = re.sub(r'((?:127\.0\.0\.1|localhost)):\d+',r'\1:<port>',value)
                value = re.sub(r'(\.(?:tsx?|mjs|js)):\d+(?::\d+)?',r'\1:<location>',value)
                return re.sub(r'(\.tsx?)\(\d+,\d+\)',r'\1(<location>)',value)
            return value
        signature = failure_signature(normalize(feedback))
        self.failure_counts[signature] = self.failure_counts.get(signature,0)+1
        count = self.failure_counts[signature]
        return {'status':'NEEDS_REPAIR','feedback':self.last_feedback,'same_error_count':count,
            'budget':self.budget(),'strategy_change_recommended':count>=3,
            'next_action':('Change repair strategy using this evidence or report a precise blocker.' if count>=3 else
                'Repair the specific source/interaction cause. For a genuine source-test defect report the exact blocker; never edit tests. Do not repeat unchanged verification.')}

    def run_tests(self):
        state = (self.fingerprint(),self.require_build)
        if self.phase!='implementation':
            return {'status':'DESIGN_REQUIRED','next_action':'save_design then begin_implementation, implement first, then verify'}
        if state==self.last_check_state and self.last_test_result is not None:
            result = self.last_test_result
            if result['status']!='GREEN':
                self.test_iterations += 1
                result = self.failed(self.last_feedback or result)
                if self.test_iterations>=self.max_test_iterations:
                    self.stop_reason = 'TDD test/fix iteration limit reached'
            return {**self.verification_feedback(result),'reused_unchanged_observation':True}
        if self.test_iterations>=self.max_test_iterations:
            self.stop_reason = 'TDD test/fix iteration limit reached'
            return {'status':'TEST_ITERATION_LIMIT','budget':self.budget()}
        self.test_iterations += 1
        try:
            result = {'status':'GREEN','checks':self.gate(self)}
        except (ValueError,RuntimeError) as error:
            result = self.failed(getattr(error,'feedback',{'error':str(error)}))
        self.last_check_state, self.last_test_result = (self.fingerprint(),self.require_build), result
        if result['status']!='GREEN' and self.test_iterations>=self.max_test_iterations:
            self.stop_reason = 'TDD test/fix iteration limit reached'
        return {**self.verification_feedback(result),'budget':self.budget()}

    def finish(self):
        self.completed = None
        result = self.run_tests()
        if result.get('status')=='GREEN':
            self.completed = {'status':'GREEN','checks':self.last_test_result['checks'],'phase':'implemented',
                'unmapped_server_actions':self.entry_binding_findings()}
            return self.verification_feedback(self.completed)
        return result

    def tool_error_feedback(self, call, error):
        result = super().tool_error_feedback(call,error)
        if call.function.name=='save_design':
            result.update(getattr(error,'feedback',{'example_arguments':deepcopy(DESIGN_EXAMPLE)}))
            result['known_ui_ids'] = list(self.plan['items'])[:20]

        return result

    def exhausted(self, reason):
        error_type = (RequirementSkipped if self.blocker else VerificationBudgetExhausted
            if self.stop_reason and self.test_iterations >= self.max_test_iterations else AgentLoopExhausted)
        error = error_type('Frontend '+self.rid+': '+reason)
        error.turns = self.calls
        error.feedback = {'budget':self.budget(),'last_failure':self.last_feedback,'blocker':self.blocker}
        return error

    def loop(self, console):
        no_progress = 0
        while True:
            self.tools = {tool.name:tool for tool in self.build_tools()}
            self.calls += 1
            console.show(f'Frontend {self.rid} | {self.phase} | model call {self.calls}',json.dumps(self.budget()))
            try:
                message = self.step(tool_choice='auto')
            except (ValueError,IncompleteModelStreamError) as error:
                self.messages.append({'role':'user','content':str(error)+' Return a smaller complete native tool batch and advance the current step.'})
                continue
            calls = message.tool_calls or []
            names, repeated = {call.function.name for call in calls}, []
            for call in calls:
                if call.function.name in READ_TOOLS:
                    try:
                        arguments = json.loads(call.function.arguments)
                    except ValueError:
                        arguments = call.function.arguments
                    key = json.dumps([call.function.name,arguments,self.revision,self.code_revision],sort_keys=True,ensure_ascii=False)
                    if key in self.read_observations:
                        repeated.append(call.function.name)
                    self.read_observations.add(key)
            self.read_batches += int(bool(names & READ_TOOLS))
            before = (self.phase,self.revision,self.code_revision,self.test_iterations)
            results = self.execute_tools(message)
            no_progress = no_progress+1 if before==(self.phase,self.revision,self.code_revision,self.test_iterations) else 0
            if self.blocker:
                raise self.exhausted(self.blocker['reason'])
            if self.completed is not None and all(json.loads(record['content'])['ok'] for record in results):
                return {**self.completed,'turns':self.calls,'budget':self.budget()}
            if self.stop_reason:
                raise self.exhausted(self.stop_reason)
            if repeated or no_progress>=3 or not calls:
                self.messages.append({'role':'user','content':json.dumps({'progress_reminder':{
                    'phase':self.phase,'repeated_reads':repeated,'rounds_without_progress':no_progress,
                    'instruction':'Reuse retained evidence. Name one precise missing fact or advance design -> initial implementation -> supplied-test acceptance. Reading remains available.'}},ensure_ascii=False)})

    def run(self, input, console):
        self.task = input
        self.pending_dependencies = False
        self.start(input)
        return self.loop(console)

    def repair_integration(self, feedback, console):
        self.require_build, self.completed = True, None
        self.messages.append({'role':'user','content':json.dumps({'final_integration_feedback':compact_feedback(feedback),
            'instruction':'Repair frontend build/integration using the remaining SAME iteration budget. All accepted suites and backend are readonly.'},ensure_ascii=False)})
        return self.loop(console)
