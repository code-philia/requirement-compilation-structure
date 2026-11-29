"""One native agent per leaf: design, implement, repair compilation in one history."""

from copy import deepcopy
import hashlib
import json
import re

from infrastructure.shared.agent import AgentTool, BaseAgent, AgentLoopExhausted
from infrastructure.shared.agent.recovery import RequirementSkipped, VerificationBudgetExhausted
from infrastructure.shared.agent.feedback import compact_feedback, failure_signature
from infrastructure.shared.agent.native_files import native_file_definition, execute_native_file
from infrastructure.shared.models.streaming import IncompleteModelStreamError
from infrastructure.shared.rag.backend import BackendRetriever
from infrastructure.stages.backend.graph import refresh_graph, obligation_mismatches, roots, closure
from infrastructure.stages.backend.transport import SERVER, sync_transport
from infrastructure.stages.backend.budget import BackendBudget, READ_TOOLS

STRINGS = {'type': 'array', 'items': {'type': 'string'}}
SHAPE = {'type': 'object', 'additionalProperties': True}
COMMON = {'description': {'type': 'string'}, 'name': {'type': 'string'},
    'input': SHAPE, 'output': SHAPE,
    'direct_read': {**STRINGS, 'description': 'Actual persistent fields read by this operation itself, excluding callees'},
    'direct_write': {**STRINGS, 'description': 'Actual persistent fields changed by this operation itself, excluding callees'},
    'callees': {**STRINGS, 'description': 'Directly called internal module IDs; total read/write and callers are derived'},
    'implementation': {'type': 'string', 'description': 'Concrete backend/src/*.ts implementation file'},
    'workflow': {**SHAPE, 'description': 'Reviewed machine, transition, branch and approval binding for workflow capabilities.'},
    'precondition': STRINGS, 'postcondition': STRINGS, 'errors': STRINGS,
    'source_refs': STRINGS}
REQUIRED = ['description','name','input','output','direct_read','direct_write','callees','implementation']
API_FIELDS = {'method': {'type':'string'}, 'path': {'type':'string'},
    'uses_request_session': {'type':'boolean',
        'description':'True for endpoints behind the shared request session guard. False for public/login endpoints.'}}

RULES = '''Complete ONE leaf requirement in this SAME conversation, in this order:
1. DESIGN: retrieve/reuse APIs and modules, define I/O, effects, callees and actual files,
   associate the requirement and resolve reported effect gaps using real direct effects
   or actual callee links, then begin_implementation. Batch independent design calls.
2. IMPLEMENT: write actual API/module code at its real owners, preserving shared callers.
3. COMPILE AND REPAIR: finish_requirement typechecks/builds the application and publishes.
   Use check_compilation for intermediate diagnostics. No tests are generated or executed;
   compilation success is the acceptance criterion, not a model-authored assertion suite.

Each phase has its main tools. Read/search stay available for concrete missing facts.
There are NO separate discovery or model-call budgets. Normally inspect enough evidence
in one or two focused batches, then advance. Repeated reads/searches cause soft progress
reminders; reuse retained results instead of browsing the whole application. Do not
implement siblings. module_context contains only parent IDs/names for module placement;
it does not assign this leaf's actions to another requirement or narrow its scope.
Implement ALL actions described in the current requirement's description.text (or text
description) AND scenarios, including actions not exercised by supplied tests. Before
begin_implementation, account for each action in the API/module descriptions and
associations, reusing a real accepted capability when suitable. A module title, lifecycle
rule or permission declaration is not an implemented action. Field-effect coverage alone
does not prove action coverage: create/update/delete may touch the same fields. Do not
omit deletion, editing, approval or supporting lookups because a parent/sibling might
handle them. Pure UI actions belong to frontend, but implement their actual server
dependencies. Preserve explicit source authorization and workflow evidence.
Use task.ui_work as the list of server actions allocated to THIS reviewed leaf, even
if a different leaf owns the page. For each server_actions item, associate
the real APIs/modules that support it, reusing existing capabilities even when another
leaf owns their code. Menu visibility and page routes do not themselves implement
business operations. Do not invent API actions for visual-only evidence. If a required
server action cannot use completed database artifacts, follow the existing blocker path.
With associate_requirement link each task.ui_work server action (exact text) to its
real HTTP API IDs. Internal-only modules still use module_ids. Review uncovered
actions before coding. For required lookups, expose the eligible values from the
reviewed business_prerequisites with stable IDs and labels. Keep filter echoes
separate from option data. Opening an editor or loading defaults is read-only
unless the source explicitly requires creating a draft at entry. Persist on the
explicit save/submit command. Trace each mutation through the real registered
handler, selected ID, authorization, state guard, related writes and result.
Make effects of one business operation atomic. Preserve separate operations and
valid rejection rules specified by the source.
The only budget is up to 10 implementation compile/fix iterations (configurable).
Publishing cached GREEN does not consume it. Repeated
unchanged failures reuse diagnostics but still count as retries. Source
compilation failures during implementation do count. Repeated failures require a new
concrete diagnosis/repair strategy or an evidenced blocker, not another identical check.

API and module DESIGN
APIs expose HTTP data/actions; reusable modules implement services, repositories,
calculations, validation, permissions, workflows and integrations. Define real function
names, input/output JSON Schemas, direct_read/direct_write, module callees, and concrete
backend/src/*.ts locations. The host derives inclusive effects, callers and requirement
associations. API input describes HTTP params/query/body/headers, output status/body and
errors. Database handles and trusted identity are internal dependencies, never client
claims. Modules may have no API. Do not invent an endpoint just to test internal code.

RAG combines BM25 with SAME-MODE read/write coverage. Inspect input/output, source meaning,
guards and extra_read/extra_write before reuse; overlap is not semantic equivalence or permission
to mutate unrelated data. Initial retrieval supplies candidate summaries, not full I/O.
Batch selected IDs in get_capabilities for exact contracts and their callee closure before
reuse. Do not fetch every candidate. Full definitions are returned once per changed record.
A retrieval miss does not prove absence. Use a targeted query for a concrete missing
shared owner, not broad repeated discovery. Unchanged reuse only needs association and
real verification. During implementation keep definitions aligned with actual code;
source-backed interface corrections do not require restarting the agent.
For small corrections use patch_capabilities with only changed fields, not complete API
definitions. Keep each native call small and valid JSON; successful batch calls persist
even if another call fails. Do not resend successful registrations.

SOURCE AUTHORITY
Use database_design.reason and the supplied schema as the authoritative persistence
decision for this leaf. Persist only fields in the write obligation; implement derived,
external or UI-only values using the agreed approach and do not materialize them as new
database columns. The union of actual effects declared by associated API/module roots
and all their callees must equal the read and write obligations independently, even for
empty arrays. Include joins, predicates, implicit mutations and real shared helpers.
When request_session_read is supplied, classify each API with uses_request_session.
The compiler automatically counts those shared reads for guarded routes, including
session restore/logout. Public login does not use the guard: declare its credential
reads and session writes on the login API itself. Do not add the shared guard as a
handwritten callee or repeat its reads in the handler. This only covers the common
request guard; other persistent middleware and action-specific authorization remain
actual callee effects. If there is no reviewed session plan, continue to declare the
existing middleware as actual callees. Record actual effects; never alter metadata
alone to conceal a database operation.

Database schema, DDL, startup data, migrations and initialization are read-only in this
stage, including after a failed check. Ordinary business DML within the obligation is
allowed. Use the existing tables and implementation for identity, ownership, permission
and workflow behavior. Template authentication handlers may be adapted to the published
schema and effects. Reuse one real shared guard/session path. Use trusted ownership and
parameterized queries. If a candidate performs extra effects, use an existing narrower
capability or implement one while preserving accepted callers. When the required behavior
cannot fit the completed database plan after trying viable implementations, call
report_blocker with the requirement ID, scenario, missing decision or canonical symbol,
and evidence. This skips the requirement, restores the best available checkpoint, and
allows independent work to continue. The database stage is already complete.
No test generation, fixture construction or source assertions are needed in this stage.
AUTHORIZATION INHERITANCE
Follow database_design.authorization, not a new locally invented permission scheme.
Use its subject/role/resource/action/scope mappings, policy_resolution, policy_refs and
enforcement_entry. authorization_startup_rows supplies the relevant persisted IR values;
verify keys match the resolver rather than assuming a table's existence means it has
grants. Reuse the published shared resolver if implemented; otherwise implement its
planned entry once and publish it as a reusable module. Include it as a real callee of
every affected API, with the actual effects for that action and scope. Split effect
records by real branch/callee if certain actions alone use hierarchy or other policy
data, while keeping one authorization entry and one shared policy implementation.
Consume the trusted principal supplied by the guard; do not parse the Cookie, query
the session again or clone the resolver to satisfy a leaf's obligation.
Do not create parallel role-name checks, query an unrelated empty policy table, insert
grants during requests, or weaken deny/default/scope behavior to fix authorization.
Trusted session identity and row-scope predicates must agree with the DB handoff.
If completed inputs genuinely cannot support this decision, report concrete evidence
and skip through the existing recovery mechanism; do not revise schema or startup data.
Old generated backend/tests files are not requirement authority or acceptance inputs.
Enforce scope in the real business queries/commands, not an invented public permission-
check endpoint whose only consumer would be a self-test. Compiler progress/compilation
feedback controls workflow; it is distinct from untrusted application evidence.

IMPLEMENTATION
For GET/POST/PUT/PATCH/DELETE JSON business APIs with literal paths or named :params,
use the compiler-owned transport file
backend/src/api/transport.generated.ts and the supplied backend/src/api/endpoint.ts helper
when it exists. Register by the actual capability ID using registerEndpoint,
registerAuthorizedEndpoint, or registerPublicEndpoint at the existing registrar.
The helper uses the same method/path the frontend calls and supplies a typed send(status, body)
callback. Use send for every successful JSON response (send(204, null) for no content);
perform runtime input validation and send real error statuses separately. Do not cast
around the generated types or independently hardcode method/path for these APIs.
Define input.params/query/body/headers as inline JSON Schemas with required fields.
Omit input.body for GET/HEAD. Put read filters in query and resource IDs in params.
For output use {success:{status:200,body:<JSON Schema>}} or an inline response body schema.
Include the actual envelope, nested fields, IDs and nullability. If implementation changes
the wire format, patch the capability and align code before finishing; the compiler
refreshes both generated copies from that definition. This is executable handoff, not
a separate design gate. Use existing route/transport mechanics for non-JSON responses
or complex Express patterns and document the actual protocol for the frontend.
Register APIs in task.registry via registerModuleApis(app,connection), already connected
by the host. Preserve earlier registrations/callers; don't rewrite host aggregators or
create duplicate APIs. Use parameterized SQL, exact decimal arithmetic where required,
trusted authorization and atomic rejection/rollback.
When template_auth.protected_api.enabled, keep the registry's createProtectedApi entry.
In existing routes outside the typed transport, use api.get/post/put/patch/delete for
login-only routes; handlers receive the trusted
{principal} from session middleware, never request.body user/role/tenant claims.
For existing routes outside the typed transport with resource/action permissions use api.authorized(method, path,
{resource, action, resolve: sharedResolver}, handler). The handler receives {principal,
scope}; enforce the returned scope in real reads/writes and record ownership checks.
Implement the sharedResolver against database_design.authorization using the supplied
AuthorizationResolver/AuthorizationDecision protocol. It has no default allow policy.
Do not silently downgrade authorization to login-only. Add resolver/guard effects and
callee links to the design. Public routes are explicitly registered through
backend/src/auth-extensions.ts before the host guard, only for source-required anonymous
access. Never remove the global guard to make one endpoint public. Reuse supplied
landing_files helper contents without rereading them. Older outputs may lack the helper;
follow their actual published session contract without importing nonexistent files.
WORKFLOW INHERITANCE
Use database_design.workflow.processes when present as the reviewed persistence and
behavior design, together with source scenarios. Missing legacy handoff does not mean
no workflow. Only implement source-required actions. Publish workflow bindings with
process/node/edge IDs and the actual shared enforcement_entry in API/module metadata.
Reuse that entry across leaves and resolve actors through the trusted session. Implement
conditional selection and parallel activated-branch joins distinctly; all/any approval
is per task with persisted participant snapshots and decisions. Preserve explicit
rejection/empty-participant policy, transactional side effects and idempotent retries.
Never substitute a status toggle or in-memory counter for required durable coordination.
If reviewed schema/obligations cannot support the behavior, report_blocker with evidence,
retain the best runnable snapshot and continue; do not edit schema/seeds or return upstream.
require_dependency declares a
necessary library; host manages installation/scripts. No production fixture shortcuts,
WHEN pre-execution, mocks or test-sensitive code. Preserve source facts and existing data.
edit_file requires path, operation, new_content. create only for exists=false; for existing
files use replace with unique exact old_content, or append/prepend. Compiler registrars
already exist. No new_path/rename or tool/arguments/changes wrappers. Batch independent
writes together. All backend tests remain readonly and are not acceptance inputs.

finish_requirement publishes only actual accepted capabilities. Reuse saved context and
failure evidence. If no backend behavior exists and effects are empty, skip_backend with
source reasoning; empty DB effects alone do not make a pure server calculation UI-only.
Report a specific blocker with evidence when progress is genuinely impossible.
'''


class BackendBuildAgent(BaseAgent):
    def __init__(self, graph, schema, rid, files, gate, *, persist=None,
            acceptance_fingerprint=None, accepted_obligations=None, **options):
        super().__init__(**options)
        self.graph, self.schema, self.rid, self.files, self.gate = deepcopy(graph), schema, rid, files, gate
        self.accepted_graph = deepcopy(graph)
        self.accepted_obligations = dict(accepted_obligations or {})
        self.logger.name = type(self).__name__ + ':' + rid
        self.persist = persist or (lambda graph: None)
        self.phase = 'design'
        self.completed = None
        self.associated = False
        self.retriever = BackendRetriever()
        self.retrieval_cache = {}
        self.capability_observations = {}
        self.revision = 0
        self.initial_ids = set(graph['apis']) | set(graph['modules'])
        self.require_build = False
        self.changed_capabilities = set()
        self.pending_dependencies = False
        self.last_feedback = None
        self.budget = BackendBudget.from_environment()
        self.acceptance_fingerprint = acceptance_fingerprint
        self.record_compiled = None
        self.acceptance_attempted = False
        self.last_check_state = None
        self.last_failure_signature = None
        self.same_failures = 0
        self.failure_counts = {}
        self.strategies = set()
        self.blocker = None
        self.read_streak = 0
        self.read_observations = set()
        self.code_revision = 0
        self.compilation_ok = False
        self.last_compile_result = None
        self.stop_reason = None
        self.no_progress_rounds = 0

    def build_system_prompt(self):
        return RULES

    def build_user_prompt(self, input):
        return {**input, 'agent_budget':self.budget.state()}

    def tool_error_feedback(self, call, error):
        result = super().tool_error_feedback(call,error)

        return result

    def build_tools(self):
        tools = []
        # Design metadata remains editable during implementation when evidence reveals a real
        # interface correction. Code-writing tools are specific to the phase.
        for kind in ('api','module'):
            fields, required = deepcopy(COMMON), list(REQUIRED)
            if kind == 'api':
                fields.update(API_FIELDS)
                required += ['method','path']
                if 'request_session_read' in self.schema:
                    required.append('uses_request_session')
            def bind_kind(selected):
                return lambda id, definition: self.upsert(selected,id,definition)
            tools.append(AgentTool('upsert_'+kind,'Define/update real I/O, direct effects, callees and implementation owner; preserve accepted callers.',
                {'type':'object','properties':{'id':{'type':'string'},'definition':{'type':'object',
                    'properties':fields,'required':required,'additionalProperties':False}},
                 'required':['id','definition'],'additionalProperties':False},bind_kind(kind)))
        tools += [AgentTool('associate_requirement','Associate API entries and module roots. Map exact task.ui_work server actions to associated HTTP API IDs.',
                {'type':'object','properties':{'api_ids':STRINGS,'module_ids':STRINGS,
                    'action_api_ids':{'type':'object','additionalProperties':STRINGS}},'required':['api_ids','module_ids'],'additionalProperties':False},self.associate),
            AgentTool('patch_capabilities','Correct existing designs using only changed fields, e.g. direct_read or callees; no source edit or test rerun needed for metadata alone.',
                {'type':'object','properties':{'patches':{'type':'array','items':{'type':'object','properties':{
                    'id':{'type':'string'},'changes':{'type':'object','properties':{**COMMON,**API_FIELDS},
                        'additionalProperties':False}},'required':['id','changes'],'additionalProperties':False}}},
                    'required':['patches'],'additionalProperties':False},self.patch_capabilities),
            AgentTool('get_capabilities','Batch selected IDs to read exact contracts and callee closure before reuse; unchanged definitions return retained-context references.',
                {'type':'object','properties':{'ids':STRINGS},'required':['ids'],'additionalProperties':False},self.get_capabilities),
            AgentTool('retrieve_schema','Read named canonical tables; already supplied tables return retained-context references.',
                {'type':'object','properties':{'names':STRINGS},'required':['names'],'additionalProperties':False},self.retrieve_schema),
            AgentTool('discard_draft','Remove only unaccepted draft capability IDs, preserving all accepted owners.',
                {'type':'object','properties':{'ids':STRINGS},'required':['ids'],'additionalProperties':False},self.discard_draft),
            AgentTool('change_repair_strategy','Record a new evidence-based diagnosis and concrete different actions after repeated failure.',
                {'type':'object','properties':{'diagnosis':{'type':'string'},'evidence':STRINGS,'actions':STRINGS},'required':['diagnosis','evidence','actions'],'additionalProperties':False},self.change_repair_strategy),
            AgentTool('report_blocker','Record the issue, skip this requirement and restore its verified checkpoint or baseline.',
                {'type':'object','properties':{'reason':{'type':'string'},'evidence':STRINGS},'required':['reason','evidence'],'additionalProperties':False},self.report_blocker)]
        if self.accepted_graph['apis'] or self.accepted_graph['modules']:
            tools.append(AgentTool('search_capabilities','Hybrid search of accepted APIs/modules for a named missing reuse candidate.',
                {'type':'object','properties':{'query':{'type':'string'}},'required':['query'],'additionalProperties':False},self.search_capabilities))
        for schema in self.files.schemas():
            name = schema['tool']
            if name not in {'read_file','list_files','search_files','edit_file','bash'}:
                continue
            if name == 'edit_file' and self.phase != 'implementation':
                continue
            description, parameters = native_file_definition(schema)
            def bind_file(selected):
                def invoke(**arguments):
                    if selected == 'edit_file' and self.phase != 'implementation':
                        raise ValueError('Complete design and begin_implementation before production edits')
                    self.completed = None
                    result = execute_native_file(self.files,selected,arguments)
                    if selected == 'edit_file' and any(c['before'] != c['after'] for c in self.files.last_changes):
                        self.code_revision += 1
                    return result
                return invoke
            tools.append(AgentTool(name,description,parameters,bind_file(name)))
        names = {tool.name for tool in tools}
        fallback_parameters = {
            'read_file': {'type':'object','properties':{'path':{'type':'string'},'start_line':{'type':'integer','minimum':1},'end_line':{'type':'integer','minimum':1}},'required':['path'],'additionalProperties':False},
            'list_files': {'type':'object','properties':{'glob':{'type':'string'},'offset':{'type':'integer','minimum':0},'limit':{'type':'integer','minimum':1}},'required':[],'additionalProperties':False},
            'search_files': {'type':'object','properties':{'query':{'type':'string'},'glob':{'type':'string'},'offset':{'type':'integer','minimum':0},'limit':{'type':'integer','minimum':1},'context':{'type':'integer','minimum':0}},'required':['query'],'additionalProperties':False},
            'edit_file': {'type':'object','properties':{'path':{'type':'string'},'operation':{'type':'string','enum':['create','replace','prepend','append']},'old_content':{'type':'string'},'new_content':{'type':'string'}},'required':['path','operation','new_content'],'additionalProperties':False},
        }
        for name, parameters in fallback_parameters.items():
            if name in names or (name == 'edit_file' and self.phase != 'implementation'):
                continue
            def fallback(_name=name, **arguments):
                if _name == 'edit_file' and self.phase != 'implementation':
                    raise ValueError('Complete design and begin_implementation before editing source')
                from infrastructure.shared.agent.tools import TOOL_REGISTRY
                if _name == 'edit_file':
                    self.completed = None
                    return execute_native_file(self.files, _name, arguments)
                return TOOL_REGISTRY[_name][0](self.files, **arguments)
            tools.append(AgentTool(name, 'Stage-owned native '+name+' fallback for implementation.',
                parameters, fallback))
        empty = {'type':'object','properties':{},'additionalProperties':False}
        if self.phase == 'design':
            tools += [AgentTool('begin_implementation','Finish API/module design and start real implementation directly, without generating tests.',empty,self.begin_implementation),
                AgentTool('skip_backend','Explain a source-backed backend-free requirement with empty effects.',
                    {'type':'object','properties':{'reason':{'type':'string'}},'required':['reason'],'additionalProperties':False},self.skip_backend)]
        else:
            tools += [AgentTool('check_compilation','Compile the actual backend sources/build; no business tests or generated fixtures.',empty,self.check_compilation),
                AgentTool('finish_requirement','Publish the actual implemented graph after successful TypeScript/build checks.',empty,self.finish),
                AgentTool('require_dependency','Declare a necessary npm dependency; host installs before compilation.',
                    {'type':'object','properties':{'name':{'type':'string'},'version':{'type':'string'},'reason':{'type':'string'}},
                        'required':['name','version','reason'],'additionalProperties':False},self.require_dependency)]
        return tools

    def upsert(self, kind, id, definition):
        other, section = ('modules','apis') if kind == 'api' else ('apis','modules')
        if id in self.graph[other]:
            raise ValueError('ID already belongs to ' + other)
        if not isinstance(id,str) or not id.strip():
            raise ValueError('Use a nonempty stable capability ID')
        if any(key not in definition for key in REQUIRED):
            raise ValueError('Supply description, name, input/output, direct effects, callees and implementation')
        for key in ('input','output'):
            if not isinstance(definition[key],dict):
                raise ValueError(key + ' must be an inline JSON Schema object')
        for key in ('direct_read','direct_write','callees'):
            if not isinstance(definition[key],list) or any(not isinstance(v,str) for v in definition[key]):
                raise ValueError(key + ' must be an array of strings')
        record = deepcopy(definition)
        record['kind'] = kind
        if kind == 'api':
            record['signature'] = {'name':record['name'],'method':record.pop('method'),'path':record.pop('path')}
            if 'uses_request_session' in record and not isinstance(record['uses_request_session'], bool):
                raise ValueError('uses_request_session must be boolean')
        previous = {key:value for key,value in self.graph[section].get(id,{}).items()
            if key not in {'read','write','callers','request_session_read'}}
        if previous == record:
            return {'unchanged':id,'next_action':'Definition is already retained; advance to tests or real implementation instead of resubmitting it.'}
        self.graph[section][id] = record
        self.changed_capabilities.add(id)
        self.completed = None
        self.revision += 1
        self.persist(self.graph)
        return {'saved':id, 'note':'Forward module references may be defined before begin_implementation/finish_requirement'}

    def associate(self, api_ids, module_ids, action_api_ids=None):
        api_ids, module_ids = list(dict.fromkeys(api_ids)), list(dict.fromkeys(module_ids))
        action_links = self.graph.setdefault('action_capabilities', {})
        if action_api_ids is not None and action_links.get(self.rid) != action_api_ids:
            action_links[self.rid] = deepcopy(action_api_ids)
            self.revision += 1
        if (self.graph['requirements'].get(self.rid) != api_ids
                or self.graph['requirement_modules'].get(self.rid) != module_ids):
            self.revision += 1
        self.graph['requirements'][self.rid] = api_ids
        self.graph['requirement_modules'][self.rid] = module_ids
        self.associated = True
        self.completed = None
        self.persist(self.graph)
        result = {'associated':self.rid}
        # Forward declarations are allowed; coverage feedback must not reject them.
        try:
            refresh_graph(self.graph,self.schema)
            result['design_feedback'] = self.design_feedback()
        except ValueError as error:
            result['design_note'] = str(error)
        return result

    def patch_capabilities(self, patches):
        saved = []
        for patch in patches:
            identity, changes = patch['id'], patch['changes']
            kind = 'api' if identity in self.graph['apis'] else 'module'
            section = 'apis' if kind == 'api' else 'modules'
            if identity not in self.graph[section]:
                raise ValueError('Unknown capability: '+identity+'; earlier successful patches remain saved')
            allowed = set(COMMON) | (set(API_FIELDS) if kind == 'api' else set())
            if not isinstance(changes,dict) or set(changes)-allowed:
                raise ValueError('Patch only declared design fields for '+identity)
            record = self.graph[section][identity]
            definition = {key:deepcopy(value) for key,value in record.items() if key in COMMON}
            if kind == 'api':
                definition.update(method=record['signature']['method'],path=record['signature']['path'])
                if 'uses_request_session' in record:
                    definition['uses_request_session'] = record['uses_request_session']
            definition.update(changes)
            self.upsert(kind,identity,definition)
            saved.append(identity)
        refresh_graph(self.graph,self.schema)
        self.persist(self.graph)
        return {'saved':saved,'design_feedback':self.design_feedback(),
            'next_action':'Metadata is updated. Reuse unchanged passing verification; only edit source if actual behavior needs repair.'}

    def design_feedback(self):
        obligations = {**self.accepted_obligations, self.rid: self.task['database_design']['obligation']}
        mismatches = obligation_mismatches(self.graph, obligations)
        extra_owners = {}
        extra_session_routes = {}
        for rid, effects in mismatches.items():
            extra = {mode: set(delta['extra']) for mode, delta in effects.items()}
            owners = {}
            for identity, record in closure(self.graph, roots(self.graph, rid)).items():
                direct_extra = {mode: sorted(fields.intersection(record.get('direct_' + mode, [])))
                    for mode, fields in extra.items()}
                if any(direct_extra.values()):
                    owners[identity] = direct_extra
                if extra_reads := sorted(extra['read'].intersection(record.get('request_session_read', []))):
                    extra_session_routes.setdefault(rid, {})[identity] = extra_reads
            if owners:
                extra_owners[rid] = owners
        action_links = self.graph.get('action_capabilities', {}).get(self.rid, {})
        api_ids = set(self.graph['requirements'].get(self.rid, []))
        actions = dict.fromkeys(action for entry in self.task.get('ui_work', []) for action in entry['server_actions'])
        unmapped = [action for action in actions if not (set(action_links.get(action, [])) & api_ids)]
        return {'obligation_mismatches':mismatches, 'unmapped_server_actions':unmapped, 'extra_effect_owners':extra_owners,
            'extra_shared_session_routes':extra_session_routes,
            'instruction':'Cover missing effects with real code and callee links. Remove extra effects from both '
                'the proposed implementation and its metadata, or use a narrower capability. Preserve earlier '
                'requirements when editing shared owners. If the reviewed DB plan cannot express the behavior, '
                'call report_blocker with evidence to skip the requirement.'}

    def discard_draft(self, ids):
        if set(ids) & self.initial_ids:
            raise ValueError('Previously accepted capabilities cannot be discarded')
        changed = False
        for key in ids:
            for section in ('apis','modules'):
                changed = changed or key in self.graph[section]
                self.graph[section].pop(key,None)
            self.changed_capabilities.discard(key)
        self.completed = None
        if changed:
            self.revision += 1
        self.persist(self.graph)
        return {'discarded_draft_ids':ids,'instruction':'Remove stale references/unused draft registrations in your current design and implementation; prior callers remain protected.'}

    def get_capabilities(self, ids):
        records = {}
        for identity,record in closure(self.graph, ids).items():
            digest = hashlib.sha256(json.dumps(record,sort_keys=True,ensure_ascii=False).encode()).hexdigest()
            if self.capability_observations.get(identity) == digest:
                records[identity] = {'cached':True,'context_reference':'Earlier get_capabilities['+identity+']',
                    'sha256':digest}
            else:
                records[identity] = deepcopy(record)
                self.capability_observations[identity] = digest
        return records

    def retrieve_schema(self, names):
        provided = self.task.get('provided_schema',{})
        return {'entities':{name:self.schema['entities'][name] for name in names if name in self.schema['entities'] and name not in provided},
            'already_supplied':{name:'Initial provided_schema['+name+']' for name in names if name in provided},
            'missing':[name for name in names if name not in self.schema['entities']]}

    def search_capabilities(self, query):
        cache_id = hashlib.sha256((query + ':' + str(self.revision)).encode()).hexdigest()[:12]
        if cache_id in self.retrieval_cache:
            return {'cached':True,'cache_id':cache_id,'context_reference':'Earlier search_capabilities result with this cache_id in the retained conversation'}
        result = self.retriever.retrieve(query, self.task['database_design']['obligation'], self.accepted_graph)
        self.retrieval_cache[cache_id] = result
        return {'cache_id':cache_id, **result}

    def begin_implementation(self):
        if self.phase != 'design':
            raise ValueError('Design is already completed; continue implementation in this retained context')
        if not self.associated:
            raise ValueError('Associate the current requirement first, including [] for genuinely empty roots')
        refresh_graph(self.graph, self.schema)
        if not roots(self.graph, self.rid):
            raise ValueError('Use skip_backend for an evidenced backend-free requirement, or define its internal capabilities')
        issues = []
        for identity, record in closure(self.graph,roots(self.graph,self.rid)).items():
            if record['description'].strip().lower() in {'placeholder','todo','tbd'} or re.search(r'\s',record['name']):
                issues.append({'id':identity,'name':record['name'],
                    'instruction':'Use the actual callable name without descriptive spaces; put explanation in description. Replace placeholder purpose.'})
        if issues:
            return {'status':'DESIGN_CORRECTION_NEEDED','issues':issues,
                'example_arguments':{'patches':[{'id':issue['id'],'changes':{
                    'name':'actualCallableName','description':'Source-backed responsibility'}} for issue in issues]},
                'next_action':'Use patch_capabilities to correct all listed items in one batch, then begin_implementation. Do not redesign or inspect unrelated files.'}
        feedback = self.design_feedback()
        if feedback['obligation_mismatches']:
            return {'status':'DESIGN_CORRECTION_NEEDED', **feedback}
        self.phase = 'implementation'
        sync_transport(self.files.output, self.graph)
        owners = [record['implementation'] for record in closure(self.graph, roots(self.graph,self.rid)).values()]
        self.files.files.update(owners)
        self.files.preferred_files.update(owners)
        self.tools = {tool.name:tool for tool in self.build_tools()}
        missing_tools = sorted({'edit_file', 'check_compilation', 'finish_requirement'} - set(self.tools))
        if missing_tools:
            raise RuntimeError('Backend implementation tool registry is incomplete: missing '
                + ', '.join(missing_tools) + '. The leaf must not be published.')
        targets = {}
        for role in ('registry',):
            path = self.task[role]
            target = self.files.path(path)
            exists = target.is_file()
            targets[role] = {'path':path,'exists':exists,
                'initial_operation':('append' if target.stat().st_size == 0 else 'replace') if exists else 'create',
                'context_reference':'Initial landing_files or earlier read_file; read only if content is missing/changed.'}
        return {'phase':self.phase,'design_completed':True,
            'unmapped_server_actions':feedback['unmapped_server_actions'],
            'transport_file': SERVER,
            'design_reference':'Earlier saved upsert/patch calls in this conversation; get_capabilities for a named missing contract.',
            'implementation_targets':targets,
            'next_action':'Implement actual API/modules, then finish_requirement to compile and publish. Do not write tests.'}

    def require_dependency(self, name, version, reason):
        if self.phase == 'design':
            raise ValueError('Complete design and begin_implementation before declaring libraries')
        if not re.fullmatch(r'(?:@[a-z0-9_.-]+/)?[a-z0-9_.-]+',name) or not re.fullmatch(r'[~^]?\d+\.\d+\.\d+(?:[-+][A-Za-z0-9.-]+)?',version) or not reason.strip():
            raise ValueError('Supply an npm registry name, explicit semver version/range, and a concrete source implementation reason')
        from infrastructure.utils.files import save_json
        path = self.files.path('backend/package.json')
        package = json.loads(path.read_text(encoding='utf-8-sig'))
        if package.get('dependencies',{}).get(name) != version:
            package.setdefault('dependencies',{})[name] = version
            save_json(path,package)
            self.pending_dependencies = True
        return {'dependency':name,'version':version,'note':'Host installs dependencies before the next real acceptance check'}

    def skip_backend(self, reason):
        if not reason.strip() or any(self.task['database_design']['obligation'].get(mode,[]) for mode in ('read','write')):
            raise ValueError('Cannot skip nonempty DB behavior; supply a source-based backend-free reason')
        if self.changed_capabilities:
            raise ValueError('Proposed capability changes must be implemented, not published by skipping')
        self.associate([],[])
        self.completed = {'status':'GREEN','backend_disposition':'frontend_or_container_only','reason':reason,
            'unmapped_server_actions':self.design_feedback()['unmapped_server_actions']}
        return self.completed

    def change_repair_strategy(self, diagnosis, evidence, actions):
        if not diagnosis.strip() or not evidence or not actions or any(not isinstance(v,str) or not v.strip() for v in [*evidence,*actions]):
            raise ValueError('Provide a concrete diagnosis, observed evidence and different repair actions')
        key = failure_signature({'failure':self.last_failure_signature,'diagnosis':diagnosis,
            'evidence':evidence,'actions':actions})
        if key in self.strategies:
            return {'already_recorded':True,'next_action':'This diagnosis/actions already occurred; implement a genuinely different repair or report a concrete blocker.'}
        self.strategies.add(key)
        self.same_failures = 0
        if self.last_failure_signature:
            self.failure_counts[self.last_failure_signature] = 0
        return {'strategy_recorded':True,'budget':self.budget.state(),
            'instruction':'Apply the concrete source repair now. The single compilation repair budget is unchanged.'}

    def report_blocker(self, reason, evidence):
        if not reason.strip() or not evidence:
            raise ValueError('Report the concrete unresolved gap and observed evidence, not a generic inability to continue')
        self.blocker = {'reason':reason,'evidence':evidence}
        return {'status':'SKIPPED','blocker':self.blocker}

    def _failed(self, feedback):
        self.last_feedback = compact_feedback(feedback)
        def normalize_locations(value):
            if isinstance(value,dict):
                return {key:normalize_locations(child) for key,child in value.items()}
            if isinstance(value,list):
                return [normalize_locations(child) for child in value]
            if isinstance(value,str):
                value = re.sub(r'(\.(?:tsx?|mjs|js)):\d+(?::\d+)?',r'\1:<location>',value)
                value = re.sub(r'((?:127\.0\.0\.1|localhost)):\d+',r'\1:<port>',value)
                return re.sub(r'(\.tsx?)\(\d+,\d+\)',r'\1(<location>)',value)
            return value
        signature = failure_signature(normalize_locations(feedback))
        self.failure_counts[signature] = self.failure_counts.get(signature,0) + 1
        self.same_failures = self.failure_counts[signature]
        self.last_failure_signature = signature
        return {'status':'NEEDS_REPAIR','feedback':self.last_feedback,
            'same_error_count':self.same_failures,'strategy_change_recommended':self.same_failures >= 3,
            'budget':self.budget.state(),'acceptance_basis':'compilation',
            'next_action':('Correct source-backed design fields/callee links with patch_capabilities, then finish_requirement. '
                'Do not edit correct source or rerun passing tests for a metadata-only gap.'
                if feedback.get('repair_target') == 'design_metadata' else
                'Call change_repair_strategy with a new evidence-based diagnosis/actions, or report_blocker.'
                if self.same_failures >= 3 else 'Repair the specific source cause, then finish_requirement; do not repeat unchanged checks.')}

    @staticmethod
    def verification_feedback(result):
        """Keep complete checks in node reports; avoid replaying passing compiler output to the model."""
        result = dict(result)
        if 'checks' in result:
            result['checks'] = {kind:({key:value for key,value in check.items() if key in
                {'returncode','tests','pass','fail','skipped','todo','reused_unchanged_sources'}}
                if isinstance(check,dict) and check.get('returncode') == 0 else compact_feedback(check))
                for kind,check in result['checks'].items()}
        return result

    def _observation_state(self):
        return (self.acceptance_fingerprint() if self.acceptance_fingerprint else self.code_revision,
            self.require_build)

    def check_compilation(self):
        if self.phase != 'implementation':
            return {'status':'DESIGN_REQUIRED','next_action':'Complete design and begin_implementation first.'}
        sync_transport(self.files.output, self.graph)
        state = self._observation_state()
        if state == self.last_check_state and self.last_compile_result is not None:
            observed = self.last_compile_result
            if self.last_compile_result.get('status') != 'GREEN':
                observed = self._failed(self.last_feedback or self.last_compile_result.get('feedback',{}))
                if self.budget.test_iterations < self.budget.max_test_iterations:
                    self.budget.test_iterations += 1
                if self.budget.test_iterations >= self.budget.max_test_iterations:
                    self.stop_reason = 'Compilation/fix iteration limit reached'
            return {**self.verification_feedback(observed),'budget':self.budget.state(),'reused_unchanged_observation':True,
                'next_action':'Reuse this result. Change the actual source cause before rerunning failed acceptance, or finish_requirement when GREEN.'}
        if self.budget.test_iterations >= self.budget.max_test_iterations:
            self.stop_reason = 'Compilation/fix iteration limit reached'
            return {'status':'COMPILE_ITERATION_LIMIT','budget':self.budget.state(),'feedback':self.last_feedback}
        self.acceptance_attempted = False
        try:
            checks = self.gate(self)
            self.compilation_ok = True
            result = {'status':'GREEN','checks':checks}
        except (ValueError,RuntimeError) as error:
            self.compilation_ok = False
            result = self._failed(getattr(error,'feedback',{'error':str(error)}))
        self.budget.test_iterations += 1
        if self.compilation_ok and self.record_compiled:
            try:
                feedback = self.validate_implementation()
            except (ValueError, RuntimeError):
                pass  # A compilation with an invalid graph is not a recovery point.
            else:
                if not feedback['obligation_mismatches']:
                    self.record_compiled(checks, self.budget.test_iterations, deepcopy(self.graph))
        self.last_check_state = self._observation_state()
        self.last_compile_result = result
        if not self.compilation_ok and self.budget.test_iterations >= self.budget.max_test_iterations:
            self.stop_reason = 'Compilation/fix iteration limit reached'
        result['budget'] = self.budget.state()
        return self.verification_feedback(result)

    def validate_implementation(self):
        refresh_graph(self.graph,self.schema)
        associated = [key for ids in self.graph['requirements'].values() for key in ids]
        associated += [key for ids in self.graph['requirement_modules'].values() for key in ids]
        unattached = self.changed_capabilities - closure(self.graph,associated).keys()
        if unattached:
            raise ValueError(f'Connect or discard unattached capabilities: {sorted(unattached)}')
        for identity,record in closure(self.graph,roots(self.graph,self.rid)).items():
            if not self.files.path(record['implementation']).is_file():
                raise ValueError(f'{identity}: implement {record["implementation"]}')
        return self.design_feedback()

    def finish(self):
        self.completed = None
        if self.phase != 'implementation':
            return {'status':'IMPLEMENTATION_REQUIRED','next_action':'Follow design -> begin_implementation -> actual code -> compilation.'}
        try:
            feedback = self.validate_implementation()
            if feedback['obligation_mismatches']:
                return self._failed(feedback)
        except (ValueError,RuntimeError) as error:
            return self._failed({'error':str(error)})
        result = self.check_compilation()
        if result.get('status') != 'GREEN':
            return result
        self.completed = {'status':'GREEN','phase':'implemented','checks':self.last_compile_result['checks'],
            'unmapped_server_actions':feedback['unmapped_server_actions']}
        return self.verification_feedback(self.completed)

    def _exhausted(self, reason):
        error_type = (RequirementSkipped if self.blocker else
            VerificationBudgetExhausted if self.stop_reason else AgentLoopExhausted)
        error = error_type(f'Backend {self.rid}: {reason}; node draft and logs retain diagnostics')
        error.turns = self.budget.calls
        error.feedback = {'last_failure':self.last_feedback,'budget':self.budget.state(),'blocker':self.blocker}
        return error

    def _loop(self, console):
        # No discovery/model-turn quotas: progress is guided by tool roles and soft
        # reminders. The sole stopping budget is implementation verification cycles.
        while True:
            self.tools = {tool.name:tool for tool in self.build_tools()}
            self.budget.calls += 1
            console.show(f'Backend {self.rid} | {self.phase} | model call {self.budget.calls}',
                json.dumps(self.budget.state(),ensure_ascii=False))
            try:
                message = self.step(tool_choice='auto')
            except (ValueError,IncompleteModelStreamError) as error:
                self.messages.append({'role':'user','content':str(error)+' Return a smaller complete native tool batch and advance the current workflow step.'})
                continue
            calls = message.tool_calls or []
            names = {call.function.name for call in calls}
            repeated = []
            for call in calls:
                if call.function.name in READ_TOOLS:
                    try:
                        arguments = json.loads(call.function.arguments)
                    except ValueError:
                        arguments = call.function.arguments
                    key = json.dumps([call.function.name,arguments,self.revision,self.code_revision],
                        ensure_ascii=False,sort_keys=True)
                    if key in self.read_observations:
                        repeated.append(call.function.name)
                    self.read_observations.add(key)
            if names & READ_TOOLS:
                self.budget.reads += 1
            self.read_streak = self.read_streak + 1 if names and names <= READ_TOOLS else 0
            before = (self.phase,self.code_revision,self.revision,self.associated,self.budget.test_iterations)
            results = self.execute_tools(message)
            after = (self.phase,self.code_revision,self.revision,self.associated,self.budget.test_iterations)
            self.no_progress_rounds = self.no_progress_rounds + 1 if before == after else 0
            for record in results:
                value = json.loads(record['content']).get('result')
                if isinstance(value,dict) and value.get('cached'):
                    repeated.append('cached lookup')
                if isinstance(value,list) and any(isinstance(item.get('result'),dict) and item['result'].get('cached') for item in value):
                    repeated.append('unchanged file/query')
            if self.blocker:
                raise self._exhausted('concrete blocker reported: '+self.blocker['reason'])
            if self.completed is not None and all(json.loads(record['content'])['ok'] for record in results):
                return {**self.completed,'turns':self.budget.calls,'budget':self.budget.state()}
            if self.stop_reason:
                raise self._exhausted(self.stop_reason)
            if repeated or self.read_streak >= 3 or self.no_progress_rounds >= 3:
                self.messages.append({'role':'user','content':json.dumps({'progress_reminder':{
                    'phase':self.phase,'repeated_reads':repeated,'consecutive_read_batches':self.read_streak,
                    'rounds_without_design_test_or_code_progress':self.no_progress_rounds,
                    'instruction':'Reuse retained evidence. Explain one precise missing fact if essential; otherwise advance design -> implementation -> compilation. Reading is still available; this is a soft progress reminder.'}},ensure_ascii=False)})
            if not calls:
                self.messages.append({'role':'user','content':'Advance the current step using its main native tools: design, begin_implementation, then edit_file/check_compilation/finish_requirement.'})

    def run(self, input, console, max_test_iterations=None):
        if max_test_iterations is not None:
            if max_test_iterations < 1:
                raise ValueError('max_test_iterations must be positive')
            self.budget.max_test_iterations = max_test_iterations
        self.task = input
        self.start(input)
        return self._loop(console)

    def repair_integration(self, feedback, console):
        self.completed = None
        self.accepted_graph = deepcopy(self.graph)
        self.retrieval_cache.clear()
        self.require_build = True
        self.messages.append({'role':'user','content':json.dumps({'final_integration_feedback':compact_feedback(feedback),
            'budget':self.budget.state(),'instruction':'Use the remaining SAME compile/fix iterations to repair shared source/build failure; preserve accepted tests.'},ensure_ascii=False)})
        return self._loop(console)
