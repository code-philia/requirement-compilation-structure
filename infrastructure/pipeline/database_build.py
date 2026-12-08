"""Reviewed database design, SQL implementation, and initialization feedback."""

from copy import deepcopy
import hashlib
import json
import re

from infrastructure.pipeline.database_design import REVIEW_FIELDS, set_request_session_reads, save_review, sync_requirement_support, build_er_schema
from infrastructure.shared.agent import AgentTool, AgentLoopExhausted
from infrastructure.shared.models.streaming import IncompleteModelStreamError
from infrastructure.shared.agent.feedback import CheckFailure
from infrastructure.shared.agent.tasks import TaskFailures
from infrastructure.shared.agent.tools import FileTools
from infrastructure.shared.models.text import TextModel
from infrastructure.shared.project.dependencies import install_dependencies
from infrastructure.shared.debugging_integration import get_debug_session
from infrastructure.stages.database.design_agent import DatabaseDesignAgent
from infrastructure.stages.database.file_agent import DatabaseFileAgent
from infrastructure.stages.database.insert_ir import InsertIR, RULES as INSERT_RULES
from infrastructure.stages.database.implementation import WIRING
from infrastructure.stages.database.runtime import initializer_source, seed_source
from infrastructure.stages.database.testing import DatabaseChecks
from infrastructure.utils.files import read_artifact, save_json, save_text
from infrastructure.utils.files import read_source, normalize_newlines
from infrastructure.utils.presentation.console import DemoConsole


from infrastructure.shared.project.authentication import POLICY as TEMPLATE_AUTH_POLICY

RULES = TEMPLATE_AUTH_POLICY + "\n" + """Implement and maintain the REAL application database using native tools.
Implementation task: request next_schema_batch, implement all supplied table DDL in
dependency order (batch independent edits), continue until batches are exhausted,
then call read_root_data and implement its startup data as per-table INSERT SQL.
One agent conversation owns that sequence. Do not traverse requirement nodes here.

Correction task: read the supplied requirement prose batch. Decide whether current
table definitions/DDL or startup INSERTs need additions or corrections, then edit
the actual responsible files. A no-change decision is valid. Do not generate a
separate design proposal, seed manifest, property mapping or read/write obligation.
Use description and scenarios as evidence: ordinary scenario-created records and
Given examples are not automatically startup presets. Never invent business rows.

During correction, derive necessary supporting persistence from functional prose even
when omitted from ER. Signed-in users/password change/logout require representable
accounts and credentials, revocable sessions, and source-defined roles/memberships.
Team isolation requires an unambiguous persisted account-to-team association AND a
persisted ownership path for each exposed resource (direct tenant key or justified FK
path). Add missing support entities/fields with upsert_entity and matching DDL/migrations
in this correction phase; do not defer them to API handlers. Choose names and shape from
the source, never a fixed application/role catalog. Current seed accounts may legitimately
share one team; preserve that data without making all future accounts share it. Business
rows without ownership need explicit source-backed initialization/migration, not a
reading-time adoption rule. Do not seed hypothetical scenario A/B data as production
records. Use read_root_data to inspect actual supplied accounts/memberships instead of
guessing them. Preserve source account credentials as hashes and declared memberships.

Use CREATE TABLE IF NOT EXISTS, actual keys/FKs/constraints, idempotent INSERTs and
dependency-ordered parent rows. Source record IDs are references, not automatically
persisted keys; resolve them to actual referenced rows. Preserve source values and
roles. Store source-required credentials with an appropriate hash, implementing or
reusing actual hashing/verification code. Do not assume an unadvertised helper exists.
If schema cannot represent supplied facts, use upsert_entity and immediately update
the corresponding SQL in this SAME loop. Logical metadata and SQL must stay in sync.
This is not a request to restart database design. Preserve unrelated schema/code/data.
Use local database migrations when needed; never drop user data or disable FKs.

SQL goes in backend/src/db/tables/<entity>.sql and db/seeds/<entity>.sql. The host
provides write_sql(entity, kind, sql) for complete SQL files: kind is table or seed.
It creates/replaces the task-owned file automatically, including existing placeholders.
Do not choose create/replace/append or provide old_content for SQL. Use edit_file only
for shared TypeScript/build/client wiring and preserve unrelated content there. Batch
independent write_sql calls; unchanged/normalized results need no resubmission.
The host
maintains ordered SQL loader lists; you may repair initialization/client/build wiring.
Do not change API/UI behavior. No seed-evidence.json or extra binding fields are needed.
finish_implementation executes real build, initialization and repeated-startup checks.
Use the error to repair the responsible files, not an imaginary metadata mapping.
After a repeated unchanged error, change repair strategy and inspect the exact cause;
if blocked, report that cause instead of repeating the same edit indefinitely.
"""

GLOBAL_IMPLEMENTATION_RULES = TEMPLATE_AUTH_POLICY + INSERT_RULES + '''Implement the complete reviewed database in ONE conversation.
The schema already considers the full ER, all requirements, authorization/process evidence
and source startup facts. Use next_schema_batch to obtain complete definitions; implement
the supplied DDL files in dependency order, batching independent writes. Then call read_root_data
to obtain the reviewed IR inventory and source authentication facts. Fetch IR rows by table
with read_insert_rows and write idempotent startup INSERTs. Implement every IR row, including
required pre-existing test data. Preserve source values, all accounts and memberships;
hash credentials securely using actual code or explicitly supplied helpers. Scenario-created
records are not startup seeds. Keep the reviewed design unless initialization proves a defect.
Before adapting authentication bootstrap/memberships, use read_database_review for the
relevant authorization_requirements. Preserve its subject/role/resource/action/scope and
policy key mappings. Implement all referenced authorization IR rows; existing source grants
are not 'configure later'. Do not introduce a second policy source or request-time grants.
Align the request guard's SQL with the shared request_session_read plan from read_root_data.
Use explicit projections. Keep password verification and credential lookup in login, and
policy/membership reads in authorization unless explicitly required to resolve the principal.
Keep resolver file/function hints for the backend stage; implement only database and
authentication startup wiring here, not business authorization APIs.
Use one clean canonical definition per SQL file. These SQL files are task-owned and may
be replaced as complete files; do not accumulate duplicate fragments or hide them in comments.
Use the reviewed exact numeric storage, keys, FKs, uniqueness and required fields. Never
silently drop data/constraints. Keep schema and SQL consistent. Apply the reviewed IR,
including its evidence-backed completions. Avoid global default tenant adoption, user/role tables absent from the reviewed schema,
or destructive startup rebuilds. If an existing output needs a schema update, use a data-preserving migration before seed loading.
The host owns initializer/seed loader lists. Implement SQL and minimal build/client wiring.
Use write_sql(entity, kind="table"|"seed", sql=COMPLETE_SQL) for all table/seed SQL.
There is no path, operation or old_content to choose. Existing placeholder files are
handled automatically. Batch independent calls, write each file once, and advance on
written/unchanged results. Use edit_file only for non-SQL shared wiring, with exact spans.
Call finish_implementation only after DDL and seed are ready. Fix concrete syntax or
initialization errors in this same conversation, then retry. If feedback shows a design error,
correct the schema or insertion IR with the respective tool before rewriting SQL. Supply
the affected evidence and explain the correction. Do not change the IR to hide wrong SQL.
'''


def fingerprint(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def synchronize_loaders(arc_dir, schema):
    from infrastructure.pipeline.database import table_batches
    output = arc_dir.parent
    order = [name for batch in table_batches(schema) for name in batch]
    paths = {name: {'path': f'backend/src/db/tables/{name}.sql'} for name in order}
    for relative, rendered, variable in (
        ('backend/src/db/initialize.ts', initializer_source(paths), 'tableFiles'),
        ('backend/src/db/seed.ts', seed_source(order), 'seedFiles'),
    ):
        path = output / relative
        if path.is_file():
            current = path.read_text(encoding='utf-8-sig')
            pattern = rf'export const {variable}: readonly string\[\] = \[[\s\S]*?\];'
            replacement = re.search(pattern, rendered).group(0)
            if not re.search(pattern, current):
                raise ValueError(f'{relative}: preserve the {variable} SQL loader declaration')
            rendered = re.sub(pattern, lambda _: replacement, current, count=1)
        save_text(path, rendered)
    for name in order:
        path = output / f'backend/src/db/seeds/{name}.sql'
        if not path.is_file():
            save_text(path, '-- No startup rows required yet.\n')
    save_json(arc_dir / 'db_schema.json', schema)


class DatabaseBuildAgent(DatabaseFileAgent):
    """SQL writes and evidence-backed schema edits share one native tool loop."""

    repair_budget = 10

    def __init__(self, arc_dir, schema, raw, *, correction=False, frozen_schema=False, **options):
        self.arc_dir, self.schema, self.raw = arc_dir, schema, raw
        self.correction, self.batch_index, self.root_read = correction, 0, correction
        self.frozen_schema = frozen_schema
        ir_path = arc_dir / 'db_insert_ir.json'
        self.inserts = InsertIR(arc_dir, schema, raw, read_artifact(arc_dir, ir_path.name)) if frozen_schema else None
        self.design_repair_allowed = False
        from infrastructure.pipeline.database import table_batches
        from infrastructure.shared.project.authentication import contract
        self.authentication = contract(arc_dir.parent)
        self.batches = table_batches(schema)
        paths = set(WIRING) | {f'backend/src/db/{kind}/{name}.sql'
            for name in schema['entities'] for kind in ('tables', 'seeds')}
        # Auth is editable application code: SQL implementation may need to adapt its
        # bootstrap/queries to the canonical schema selected by global design.
        auth_paths = {p.relative_to(arc_dir.parent).as_posix()
            for p in (arc_dir.parent/'backend/src/auth').glob('*.ts')}
        paths.update(auth_paths)
        if self.authentication['enabled']:
            paths.add('backend/src/app.ts')
        paths.discard('backend/src/api/register.ts')
        files = FileTools(arc_dir.parent, ['backend/src/db', 'backend/src/auth', 'backend/src/app.ts', 'backend/scripts', 'backend/src/server.ts',
            'package.json', 'backend/package.json', 'backend/tsconfig.json'],
            stage='database', files=sorted(paths), writable=paths, readable=paths, discovery=True)
        files.defer_context_files = True
        files.replaceable_files = {p for p in paths if p.endswith('.sql')}
        self.design = DatabaseDesignAgent(schema, {}, mode='implementation',
            persist=lambda: save_json(arc_dir / 'db_schema.json', schema))
        super().__init__(GLOBAL_IMPLEMENTATION_RULES if frozen_schema else RULES, files, self.check_database, **options)

    def build_tools(self):
        tools = super().build_tools()
        # Compatibility for the exact former failure: a full task-owned SQL
        # proposal with no old_content. Never relax shared-file edit semantics.
        for index,tool in enumerate(tools):
            if tool.name!='edit_file':
                continue
            original = tool.handler
            def edit_wiring_or_sql(_original=original, **arguments):
                path = arguments.get('path','')
                match = re.fullmatch(r'backend/src/db/(tables|seeds)/([A-Za-z_][A-Za-z0-9_]*)\.sql',path) if isinstance(path,str) else None
                if (match and arguments.get('operation') in {'create','replace'} and not arguments.get('old_content')
                        and 'new_content' in arguments and not set(arguments)-{'path','operation','new_content','old_content'}):
                    result = self.write_sql(match[2],'table' if match[1]=='tables' else 'seed',arguments['new_content'])
                    return {**result,'normalized_tool':'write_sql',
                        'instruction':'SQL is task-owned. Host handled create/replace; use write_sql directly next time. No need to resend this successful call.'}
                return _original(**arguments)
            tools[index] = AgentTool(tool.name,tool.description,tool.parameters,edit_wiring_or_sql)
        tools.append(AgentTool('write_sql',
            'Save ONE complete task-owned SQL file. Host derives the path and creates/replaces it. '
            'No operation/old_content/path. Example: {"entity":"actual_table","kind":"seed","sql":"-- No startup rows required.\\n"}. '
            'Batch independent calls; do not resend written/unchanged files.',
            {'type':'object','properties':{'entity':{'type':'string'},
                'kind':{'type':'string','enum':['table','seed']},
                'sql':{'type':'string','description':'Complete literal SQL file content, not a patch or fragment.'}},
                'required':['entity','kind','sql'],'additionalProperties':False},self.write_sql))
        for tool in self.design.build_tools():
            if tool.name == 'retrieve_entity':
                tools.append(tool)
            elif tool.name == 'upsert_entity' and (not self.frozen_schema or self.design_repair_allowed):
                tools.append(AgentTool(tool.name, 'Repair logical metadata, then edit matching SQL in this loop.',
                    tool.parameters, self.upsert_entity))
        if self.inserts:
            for tool in self.inserts.tools():
                if tool.name == 'read_insert_rows':
                    tools.append(tool)
                elif self.design_repair_allowed:
                    def revise(_handler=tool.handler, **arguments):
                        self.accepted = None
                        self._turn_progress = True
                        return _handler(**arguments)
                    tools.append(AgentTool(tool.name, tool.description, tool.parameters, revise))
        if self.inserts:
            tools.append(
                AgentTool('read_database_review', 'Read persistence, authorization mappings, startup dependencies and effects for requirement IDs, or list IDs with [].',
                    {'type':'object','properties':{'ids':REVIEW_FIELDS['rows'] | {'description':'Requirement IDs'}},
                        'required':['ids'],'additionalProperties':False}, self.read_database_review))
        if self.inserts and self.design_repair_allowed:
            tools.extend([
                AgentTool('revise_database_review', 'Update a reviewed requirement when a SQL repair changes its persistence decisions or effects.',
                    {'type':'object','properties':REVIEW_FIELDS,'required':[key for key in REVIEW_FIELDS if key != 'data_actions'],'additionalProperties':False},
                    self.revise_database_review),
                AgentTool('revise_request_session_reads', 'Update the single shared guard projection if its canonical fields change during database repair.',
                    {'type':'object','properties':{'read':REVIEW_FIELDS['read']},'required':['read'],
                        'additionalProperties':False}, self.revise_request_session_reads),
            ])
        if not self.correction:
            tools.extend([
                AgentTool('next_schema_batch', 'Get the next dependency-ordered schema batch; implement it before requesting the next.',
                    {'type': 'object', 'properties': {}, 'additionalProperties': False}, self.next_schema_batch),
                AgentTool('read_root_data', 'Read the original root data after implementing all schema batches. No path or mappings required.',
                    {'type': 'object', 'properties': {}, 'additionalProperties': False}, self.read_root_data),
            ])
        else:
            tools.append(AgentTool('read_root_data','Read original account/role/team and other startup facts while correcting schema; do not invent seed values.',
                {'type':'object','properties':{},'additionalProperties':False},self.read_root_data))
        return tools

    def write_sql(self, entity, kind, sql):
        """Whole-file upsert only inside this database task's SQL ownership scope."""
        if not isinstance(entity,str) or not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*',entity) or entity not in self.schema['entities']:
            raise ValueError('Choose an existing canonical entity from next_schema_batch/schema_inventory')
        folders = {'table':'tables','seed':'seeds'}
        if not isinstance(kind,str) or kind not in folders or not isinstance(sql,str) or not sql.strip():
            raise ValueError('Supply kind=table|seed and complete nonempty SQL (a comment is allowed for an empty seed file)')
        relative = f'backend/src/db/{folders[kind]}/{entity}.sql'
        target = self.files.path(relative)
        if not self.files.can_write(relative) or relative not in self.files.replaceable_files:
            raise ValueError('SQL file is outside this task ownership scope: '+relative)
        content = normalize_newlines(sql)
        if not content.endswith('\n'):
            content += '\n'
        current = read_source(target) if target.is_file() else None
        digest = hashlib.sha256(content.encode()).hexdigest()
        if current==content:
            return {'status':'unchanged','path':relative,'sha256':digest,
                'next_action':'Identical content is already saved. Advance to another file or finish_implementation.'}
        operation = 'create' if current is None else 'append' if current=='' else 'replace'
        arguments = {'tool':'edit_file','path':relative,'operation':operation,'new_content':content}
        if operation=='replace':
            arguments['old_content'] = current
        self.accepted = None
        try:
            self.files.execute([arguments])
        except (ValueError,RuntimeError,OSError) as error:
            self._turn_failed = True
            self.last_feedback = getattr(error,'feedback',{'error':str(error)})
            return {'status':'NEEDS_REPAIR','feedback':self.last_feedback,
                'next_action':'Correct this write_sql call only; previously written SQL files remain saved.'}
        self._turn_progress = True
        self._seen_writes.add((relative,digest))
        return {'status':'written','path':relative,'sha256':digest,
            'next_action':'Complete SQL is saved. Advance; do not reread or resubmit it unless real initialization feedback requires a correction.'}

    def run(self, input, max_turns=60, feedback=None, console=None, label='Implement complete database'):
        """One total call limit; concrete feedback stays in the same conversation."""
        console = console or DemoConsole(False)
        self.task, self.accepted, self.last_feedback = input, None, feedback
        self._seen_writes = set()
        self._turn_failed = self._turn_progress = False
        self.start(input)
        for turn in range(1,max_turns+1):
            self._turn_failed = self._turn_progress = False
            self.tools = {tool.name: tool for tool in self.build_tools() if tool.name != 'bash'}
            console.show(f'{label} | Native agent {turn}/{max_turns}',
                'Implement the reviewed schema and startup data; finish_implementation verifies the complete result.')
            try:
                message = self.step(tool_choice='auto')
            except (ValueError,IncompleteModelStreamError) as error:
                self.last_feedback = {'error':str(error)}
                self.messages.append({'role':'user','content':str(error)+' Return a smaller complete native tool batch.'})
                continue
            results = self.execute_tools(message)
            if self.accepted is not None and not self._turn_failed and all(json.loads(item['content'])['ok'] for item in results):
                return {'status':'GREEN','turns':turn,'checks':self.accepted}
            if not message.tool_calls:
                self.messages.append({'role':'user','content':'Use native tools to implement the remaining SQL or call finish_implementation. A text-only answer is not completion.'})
        error = AgentLoopExhausted(f'{label}: {max_turns} calls exhausted; complete database has not passed acceptance')
        error.turns, error.feedback = max_turns, self.last_feedback
        raise error

    def upsert_entity(self, **arguments):
        result = self.design.upsert_entity(**arguments)
        name = arguments['name']
        for kind in ('tables', 'seeds'):
            path = f'backend/src/db/{kind}/{name}.sql'
            self.files.files.add(path)
            self.files.readable.add(path)
            self.files.writable.add(path)
            self.files.replaceable_files.add(path)
        self.accepted = None
        if self.inserts:
            self.task['schema_inventory'][name] = list(self.schema['entities'][name]['fields'])
        self._turn_progress = not bool(result.get('unchanged')) or self._turn_progress
        return {**result, 'next_action': 'Update matching DDL/INSERTs before finish_implementation.'}

    def read_database_review(self, ids):
        reviews = self.inserts.document['requirement_reviews']
        return {'reviews': {rid: reviews[rid] for rid in ids if rid in reviews}} if ids else {'ids': list(reviews)}

    def revise_database_review(self, requirement_id, **review):
        if requirement_id not in self.inserts.document['requirement_reviews']:
            raise ValueError('Use a requirement ID from read_database_review')
        save_review(self.inserts, requirement_id, **review)
        self.accepted = None
        self._turn_progress = True
        return {'updated': requirement_id}

    def revise_request_session_reads(self, read):
        set_request_session_reads(self.schema, read)
        self.accepted = None
        self._turn_progress = True
        return {'request_session_read': self.schema['request_session_read']}

    def next_schema_batch(self):
        if self.batch_index >= len(self.batches):
            return {'status': 'ALL_BATCHES_SUPPLIED', 'next_action': 'read_root_data'}
        names = self.batches[self.batch_index]
        self.batch_index += 1
        return {'batch': self.batch_index, 'total': len(self.batches),
            'entities': {name: self.schema['entities'][name] for name in names},
            'output_paths': {name: f'backend/src/db/tables/{name}.sql' for name in names},
            'write_tool':{'name':'write_sql','kind':'table','entity':'one of these entity names',
                'sql':'complete CREATE TABLE SQL; host handles existing/missing files'}}

    def read_root_data(self):
        if not self.correction and self.batch_index < len(self.batches):
            raise ValueError('Implement the remaining schema batches before reading root data')
        if not self.correction and not self.inserts:
            from infrastructure.pipeline.database import inspect_ddl, table_batches
            names = [name for batch in table_batches(self.schema) for name in batch]
            inspect_ddl(self.arc_dir.parent, self.schema, names)
        self.root_read = True
        if self.inserts:
            accounts = [row for row in self.raw.get('data', [])
                if row.get('entity') == 'test account' and row.get('lifecycle', 'SEED') == 'SEED']
            return {'template_auth': self.authentication, 'source_accounts': accounts,
                'request_session_read': self.schema.get('request_session_read'),
                'authorization_requirements': [rid for rid, review in self.inserts.document['requirement_reviews'].items()
                    if review.get('authorization', {}).get('required')],
                'insert_inventory': {row['id']: row['entity'] for row in self.inserts.document['rows'].values()},
                'instruction': 'Read IR rows by table with read_insert_rows. Implement their exact values. '
                    'Use source accounts only for secure auth bootstrap. Read relevant authorization reviews '
                    'with read_database_review before adapting account/role/membership mappings.'}
        return {'template_auth': self.authentication, 'data': deepcopy(self.raw.get('data', [])),
            'instruction': 'The template bootstrap is only a starting example. Inspect and adapt it to the final canonical schema: preserve all source credentials and memberships, avoid duplicate seed mechanisms, and update auth runtime queries/initialization if table names or fields changed. Accounts in other source shapes must also be resolved from source evidence. Preserve other original SEED records. Use write_sql(entity, kind="seed", sql=COMPLETE_INSERT_SQL), '
                'even when a seed placeholder already exists. For a table without startup rows, write a comment. '
                'No operation or old_content. Future CREATED/DERIVED rows are not startup data.'}

    def finish(self):
        result = super().finish()
        if self.inserts and result['status'] == 'NEEDS_REPAIR' and self.root_read:
            self.design_repair_allowed = True
            result['design_repair'] = ('If the diagnosis warrants changing the reviewed design, '
                'use upsert_entity or the insertion IR tools next, then regenerate matching SQL. '
                'Use read_database_review and revise_database_review if a repair changes affected requirements. Preserve all source prerequisites.')
        return result

    def check_database(self):
        if not self.root_read:
            raise ValueError('Read and implement root data before completion')
        self.design.ensure_complete()
        data = self.raw.get('data', [])
        seeds = [row for row in data if isinstance(row, dict) and row.get('lifecycle', 'SEED') == 'SEED'] if isinstance(data, list) else []
        business_seeds = [row for row in seeds if row.get('entity') != 'test account']
        if not self.inserts and business_seeds and not any(re.search(r'\bINSERT\b', path.read_text(encoding='utf-8-sig'), re.I)
                for path in (self.arc_dir.parent / 'backend/src/db/seeds').glob('*.sql')):
            raise ValueError('Root data declares startup rows; implement their INSERT SQL before finishing')
        assertions = self.inserts.validate() if self.inserts else []
        if self.inserts:
            sync_requirement_support(self.schema, self.inserts)
        synchronize_loaders(self.arc_dir, self.schema)
        result = DatabaseChecks(self.arc_dir.parent, self.schema, validation_data=assertions).run()
        save_json(self.arc_dir / 'db_checks.json',
            {'status': 'GREEN' if result['returncode'] == 0 else 'FAILED', 'checks': result})
        if result['returncode']:
            if self.inserts and (failure := result.get('insert_failure')):
                rows = self.inserts.select(ids=[failure['id']])['rows']
                entity = failure['entity']
                result['insert_repair'] = {
                    'row': rows.get(failure['id']),
                    'seed_path': f'backend/src/db/seeds/{entity}.sql',
                    'instruction': 'Complete the INSERT for this IR row in the seed SQL, then retry. '
                        'Only revise the IR if its design is wrong, keeping the test prerequisite satisfied.',
                }
            raise CheckFailure('Database initialization needs repair', result)
        return {'status': 'GREEN', 'checks': result}


def implement_database(arc_dir, pause=False, max_turns=60, *, frozen_schema=False):
    schema, raw = read_artifact(arc_dir, 'db_schema.json'), read_artifact(arc_dir, 'requirements.json')
    console = DemoConsole(pause)
    synchronize_loaders(arc_dir, schema)
    install_dependencies(arc_dir.parent)
    try:
        agent = DatabaseBuildAgent(arc_dir, schema, raw, frozen_schema=frozen_schema, model=TextModel(json_mode=False))
        result = agent.run({'task': 'Implement schema batches, then the reviewed insertion IR.' if frozen_schema else 'Implement schema batches, then original root data.', 'template_auth':agent.authentication,
            'schema_inventory': {name: list(entity['fields']) for name, entity in schema['entities'].items()},
            'schema_batches': agent.batches}, max_turns=max_turns, console=console, label='Implement database')
        if frozen_schema:
            save_json(arc_dir / 'db_schema.json', schema)
            save_json(arc_dir / 'db_requirement_support.json', schema['requirement_support'])
        report = {'status': 'GREEN', 'entities': len(schema['entities']), 'turns': result['turns']}
    except Exception as error:
        report = {'status': 'FAILED', 'error': str(error)}
        save_json(arc_dir / 'db_implementations.json', report)
        raise
    save_json(arc_dir / 'db_implementations.json', report)
    return report


def build_database(input_dir, arc_dir, pause=False):
    """One public stage: global design, SQL/seed implementation, final acceptance."""
    build_er_schema(input_dir, arc_dir, pause=pause)
    implemented = implement_database(arc_dir, pause=pause, frozen_schema=True)
    schema = read_artifact(arc_dir, 'db_schema.json')
    report = {**implemented,'mode':'schema_and_insert_ir_then_implementation',
        'insert_ir':'db_insert_ir.json',
        'requirements_considered':len(schema['requirement_support']),
        'requirement_support':'db_requirement_support.json',
        'verification':{'database':{'status':'GREEN','result':read_artifact(arc_dir,'db_checks.json')['checks']}}}
    save_json(arc_dir/'database_build.json',report)
    return report


def requirement_text(node):
    description = node.get('description', '')
    if isinstance(description, dict):
        description = description.get('text', '')
    return '\n'.join((str(node.get('name', '')), str(description),
        json.dumps(node.get('scenarios', []), ensure_ascii=False)))


def correct_database(input_dir, arc_dir, pause=False, max_turns=20):
    # No normalization of scenarios, strict field extraction or obligation contract.
    raw, schema = read_artifact(arc_dir, 'requirements.json'), read_artifact(arc_dir, 'db_schema.json')
    nodes = []
    def visit(node):
        nodes.append(node)
        for child in node.get('children', []) or []:
            visit(child)
    visit(raw)
    console, model = DemoConsole(pause), TextModel(json_mode=False)
    failures = TaskFailures(arc_dir, 'correct_db', console)
    report = {'status': 'RUNNING', 'batches': []}
    path = arc_dir / 'db_corrections.json'
    for offset in range(0, len(nodes), 5):
        batch = nodes[offset:offset + 5]
        ids = [node.get('id', str(offset + index)) for index, node in enumerate(batch)]
        label = 'batch ' + str(offset // 5 + 1)
        with failures.task(label):
            agent = DatabaseBuildAgent(arc_dir, schema, raw, correction=True, model=model)
            agent.run({'task': 'Review these requirements; repair actual database code only where needed.',
                'requirements_text': '\n\n---\n\n'.join(requirement_text(node) for node in batch),
                'schema_inventory': {name: list(entity['fields']) for name, entity in schema['entities'].items()}},
                max_turns=max_turns, console=console, label='Correct database '+label)
            # Use debugging module checkpoint
            debug_session = get_debug_session()
            if debug_session:
                debug_session.checkpoint(
                    f"[correct_db] {label}: Publish requirement-driven database code corrections",
                    stage='correct_db', task=label,
                    action='Publish requirement-driven database code corrections', status='GREEN'
                )
        report['batches'].append({'requirements': ids, **failures.report['tasks'][label]})
        save_json(path, report)
    report['status'] = 'COMPLETED_WITH_FAILURES' if any(
        item['status'] == 'FAILED' for item in report['batches']) else 'GREEN'
    save_json(path, report)
    failures.finish()
    return report
