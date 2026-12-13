"""Reviewed database design, SQL implementation, and initialization feedback."""

import hashlib
import json
import re

from infrastructure.stages.obligations import DATA_RULES
from infrastructure.config import load_compiler_config
from infrastructure.pipeline.database_design import REVIEW_FIELDS, set_request_session_reads, save_review, sync_requirement_support, build_er_schema
from infrastructure.shared.agent import AgentTool, AgentLoopExhausted
from infrastructure.shared.models.streaming import IncompleteModelStreamError
from infrastructure.shared.agent.feedback import CheckFailure
from infrastructure.shared.agent.tools import FileTools
from infrastructure.shared.models.text import TextModel
from infrastructure.shared.project.dependencies import install_dependencies
from infrastructure.shared.project.authorization_matrix import MATRIX_FILES, MATRIX_MODULE, publish_authorization_matrix
from infrastructure.stages.backend.evidence import load_evidence
from infrastructure.stages.database.design_agent import DatabaseDesignAgent
from infrastructure.stages.database.file_agent import DatabaseFileAgent
from infrastructure.stages.database.insert_ir import InsertIR, RULES as INSERT_RULES
from infrastructure.stages.database.runtime import initializer_source, seed_source
from infrastructure.stages.database.testing import DatabaseChecks
from infrastructure.utils.files import read_artifact, save_json, save_text
from infrastructure.utils.files import read_source, normalize_newlines
from infrastructure.utils.presentation.console import DemoConsole


from infrastructure.shared.project.authentication import contract, DATABASE_POLICY, database_auth_context

WIRING = (
    "backend/src/db/client.ts", "backend/src/db/initialize.ts", "backend/src/db/setup.ts",
    "backend/src/db/seed.ts", "backend/src/server.ts", "backend/src/app.ts",
    "backend/scripts/copy-db.mjs", "package.json", "backend/package.json", "backend/tsconfig.json",
)

IMPLEMENTATION_RULES = INSERT_RULES + '''Implement the complete reviewed database in ONE conversation.
The schema already considers any supplied ER, all requirements, authorization/process evidence
and source startup facts. Use next_schema_batch to obtain complete definitions; implement
the supplied DDL files in dependency order, batching independent writes. Then call read_root_data
to obtain the reviewed IR inventory and source authentication facts. Fetch IR rows by table
with read_insert_rows and write idempotent startup INSERTs. Implement every IR row, including
required pre-existing test data. Preserve source values, all accounts and memberships;
hash credentials securely using actual code or explicitly supplied helpers. Scenario-created
records are not startup seeds. Keep the reviewed design unless initialization proves a defect.
When template_auth.enabled is false, implement only source-required identity data in the
reviewed schema. For accounts explicitly provided in root_description, initialize secure
password hashes consistent with the intended login implementation, never plaintext.
When enabled, reuse the compiler's bootstrap accounts and their IDs.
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
    predefined_login = contract(output)["enabled"]
    order = [name for batch in table_batches(schema) for name in batch]
    paths = {name: {'path': f'backend/src/db/tables/{name}.sql'} for name in order}
    for relative, rendered, variable in (
        ('backend/src/db/initialize.ts', initializer_source(paths, predefined_login=predefined_login), 'tableFiles'),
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

    compact_history = True

    def __init__(self, arc_dir, schema, raw, **options):
        self.arc_dir, self.schema, self.raw = arc_dir, schema, raw
        self.batch_index, self.root_read = 0, False
        ir_path = arc_dir / 'db_insert_ir.json'
        self.inserts = InsertIR(arc_dir, schema, raw, read_artifact(arc_dir, ir_path.name))
        self.design_repair_allowed = False
        from infrastructure.pipeline.database import table_batches
        self.authentication = database_auth_context(contract(arc_dir.parent))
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
        files = FileTools(arc_dir.parent, ['backend/src/db', 'backend/src/auth', 'backend/src/app.ts', 'backend/scripts', 'backend/src/server.ts',
            'package.json', 'backend/package.json', 'backend/tsconfig.json'],
            stage='database', files=sorted(paths), writable=paths - MATRIX_FILES, readable=paths, discovery=True)
        files.defer_context_files = True
        files.replaceable_files = {p for p in paths if p.endswith('.sql')}
        self.design = DatabaseDesignAgent(schema, {}, mode='implementation',
            persist=lambda: save_json(arc_dir / 'db_schema.json', schema))
        rules = DATABASE_POLICY if self.authentication["enabled"] else ""
        super().__init__(rules + DATA_RULES + IMPLEMENTATION_RULES, files, self.check_database, **options)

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
            elif tool.name == 'upsert_entity' and self.design_repair_allowed:
                tools.append(AgentTool(tool.name, 'Repair logical metadata, then edit matching SQL in this loop.',
                    tool.parameters, self.upsert_entity))
        for tool in self.inserts.tools():
            if tool.name == 'read_insert_rows':
                tools.append(tool)
            elif self.design_repair_allowed:
                def revise(_handler=tool.handler, **arguments):
                    self.accepted = None
                    self._turn_progress = True
                    return _handler(**arguments)
                tools.append(AgentTool(tool.name, tool.description, tool.parameters, revise))
        tools.append(
            AgentTool('read_database_review', 'Read persistence, authorization mappings, startup dependencies and effects for requirement IDs, or list IDs with [].',
                {'type':'object','properties':{'ids':REVIEW_FIELDS['rows'] | {'description':'Requirement IDs'}},
                    'required':['ids'],'additionalProperties':False}, self.read_database_review))
        if self.design_repair_allowed:
            tools.extend([
                AgentTool('revise_database_review', 'Update a reviewed requirement when a SQL repair changes its persistence decisions or effects.',
                    {'type':'object','properties':REVIEW_FIELDS,'required':[key for key in REVIEW_FIELDS if key not in {'data_actions', 'step_obligations'}],'additionalProperties':False},
                    self.revise_database_review),
                AgentTool('revise_request_session_reads', 'Update the single shared guard projection if its canonical fields change during database repair.',
                    {'type':'object','properties':{'read':REVIEW_FIELDS['read']},'required':['read'],
                        'additionalProperties':False}, self.revise_request_session_reads),
            ])
        tools.extend([
            AgentTool('next_schema_batch', 'Get the next dependency-ordered schema batch; implement it before requesting the next.',
                {'type': 'object', 'properties': {}, 'additionalProperties': False}, self.next_schema_batch),
            AgentTool('read_root_data', 'Read the reviewed startup data after implementing all schema batches.',
                {'type': 'object', 'properties': {}, 'additionalProperties': False}, self.read_root_data),
        ])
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

    def run(self, input, max_turns=None, feedback=None, console=None, label='Implement complete database'):
        """One total call limit; concrete feedback stays in the same conversation."""
        max_turns = load_compiler_config().agent_max_turns if max_turns is None else max_turns
        console = console or DemoConsole(False)
        self.task, self.accepted, self.last_feedback = input, None, feedback
        self._seen_writes = set()
        self.failed_submissions = 0
        repair_budget = load_compiler_config().build_repair_iterations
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
            if self.failed_submissions > repair_budget:
                break
            if not message.tool_calls:
                self.messages.append({'role':'user','content':'Use native tools to implement the remaining SQL or call finish_implementation. A text-only answer is not completion.'})
        error = AgentLoopExhausted(f'{label}: acceptance exhausted after {turn} model turns and '
                                   f'{max(0, self.failed_submissions - 1)} repair submissions')
        error.turns, error.feedback = turn, self.last_feedback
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
        if self.batch_index < len(self.batches):
            raise ValueError('Implement the remaining schema batches before reading root data')
        self.root_read = True
        return {'template_auth_enabled': self.authentication['enabled'],
            'root_description': self.inserts.root_description,
            'request_session_read': self.schema.get('request_session_read'),
            'authorization_requirements': [rid for rid, review in self.inserts.document['requirement_reviews'].items()
                if review.get('authorization', {}).get('required')],
            'insert_inventory': {row['id']: row['entity'] for row in self.inserts.document['rows'].values()},
            'instruction': 'Read IR rows by table with read_insert_rows. Implement their exact values. '
                'Read relevant authorization reviews with read_database_review before adapting '
                'account/role/membership mappings. Only an enabled starter supplies bootstrap accounts.'}

    def finish(self):
        result = super().finish()
        if result['status'] == 'NEEDS_REPAIR':
            self.failed_submissions += 1
        if result['status'] == 'NEEDS_REPAIR' and self.root_read:
            self.design_repair_allowed = True
            result['design_repair'] = ('If the diagnosis warrants changing the reviewed design, '
                'use upsert_entity or the insertion IR tools next, then regenerate matching SQL. '
                'Use read_database_review and revise_database_review if a repair changes affected requirements. Preserve all source prerequisites.')
        return result

    def check_database(self):
        if not self.root_read:
            raise ValueError('Read and implement root data before completion')
        self.design.ensure_complete()
        assertions = self.inserts.validate()
        sync_requirement_support(self.schema, self.inserts)
        synchronize_loaders(self.arc_dir, self.schema)
        result = DatabaseChecks(self.arc_dir.parent, self.schema, validation_data=assertions).run()
        save_json(self.arc_dir / 'db_checks.json',
            {'status': 'GREEN' if result['returncode'] == 0 else 'FAILED', 'checks': result})
        if result['returncode']:
            if failure := result.get('insert_failure'):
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


def implement_database(arc_dir, pause=False, max_turns=None):
    schema, raw = read_artifact(arc_dir, 'db_schema.json'), read_artifact(arc_dir, 'requirements.json')
    console = DemoConsole(pause)
    authorization = load_evidence(arc_dir).get("authorization")
    publish_authorization_matrix(arc_dir.parent, authorization)
    synchronize_loaders(arc_dir, schema)
    install_dependencies(arc_dir.parent)
    try:
        agent = DatabaseBuildAgent(arc_dir, schema, raw, model=TextModel(json_mode=False))
        task = {'task': 'Implement schema batches, then the reviewed insertion IR.', 'template_auth':agent.authentication,
            'schema_inventory': {name: list(entity['fields']) for name, entity in schema['entities'].items()},
            'schema_batches': agent.batches}
        if authorization:
            task['authorization_matrix'] = {
                'module': MATRIX_MODULE,
                'instruction': 'The compiler has installed the global policy. Preserve canonical role IDs and unit '
                               'bindings from source data in the trusted session principal; business handlers use the matrix later.',
            }
        result = agent.run(task, max_turns=max_turns, console=console, label='Implement database')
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
    """Attempt SQL implementation even when some design decisions remain unresolved."""
    failures = []
    try:
        schema = build_er_schema(input_dir, arc_dir, pause=pause)
        failures.extend(schema.get("design_failures", []))
    except Exception as error:
        failures.append({"phase": "design", "error": str(error)})
    if not (arc_dir / "db_schema.json").is_file():
        save_json(arc_dir / "db_schema.json", {"entities": {}, "requirement_support": {}, "status": "PARTIAL"})
    schema = read_artifact(arc_dir, "db_schema.json")
    if not (arc_dir / "db_insert_ir.json").is_file():
        InsertIR(arc_dir, schema, read_artifact(arc_dir, "requirements.json")).save()
    try:
        implemented = implement_database(arc_dir, pause=pause)
    except Exception as error:
        implemented = {"status": "FAILED", "error": str(error)}
        failures.append({"phase": "implementation", "error": str(error)})
    report = {**implemented, "status": "PARTIAL" if failures else implemented["status"],
        "mode": "schema_and_insert_ir_then_implementation", "failures": failures,
        "insert_ir": "db_insert_ir.json", "requirement_support": "db_requirement_support.json",
        "requirements_considered": len(schema.get("requirement_support", {}))}
    if (arc_dir / "db_checks.json").is_file():
        report["verification"] = {"database": read_artifact(arc_dir, "db_checks.json")}
    save_json(arc_dir / "database_build.json", report)
    return report
