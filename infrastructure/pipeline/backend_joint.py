"""One traversal: hybrid retrieval, node-local design and implementation in one agent."""

from copy import deepcopy
import hashlib
import json

from infrastructure.shared.agent.tools import FileTools
from infrastructure.shared.agent.incremental import RequirementCheckpoints
from infrastructure.shared.agent.recovery import RequirementSkipped, implementation_task, final_checks, complete_report
from infrastructure.shared.agent.feedback import CheckFailure
from infrastructure.shared.models.text import TextModel
from infrastructure.shared.rag.backend import BackendRetriever
from infrastructure.shared.project.dependencies import install_dependencies
from infrastructure.stages.backend.build_agent import BackendBuildAgent
from infrastructure.stages.backend.graph import empty_graph, refresh_graph, publish_graph, roots, closure, obligation_mismatches
from infrastructure.stages.backend.transport import SERVER
from infrastructure.stages.requirements.ui_work import server_work_for
from infrastructure.stages.backend.ui_work_planning import prepare_ui_work
from infrastructure.stages.backend.context import load_context, requirement_context, requirement_schema
from infrastructure.stages.backend.implementation_context import source_context, evidence_filename
from infrastructure.stages.backend.foundation import design_backend_foundation
from infrastructure.stages.backend.modules import publish_registries, AGGREGATOR, ROOT
from infrastructure.stages.backend.testing import BackendChecks
from infrastructure.stages.backend.check_cache import BackendCheckCache
from infrastructure.utils.files import read_artifact, save_json
from infrastructure.utils.presentation.console import DemoConsole


STAGE = 'build_backend'


def traversal(tree):
    """Implement dependency-ordered leaves only; ancestor rules remain context."""
    return list(tree.leaves)


def implementation_inputs(graph, schema, rid):
    records = closure(graph, roots(graph,rid))
    return {'version':'native_joint_backend_v12_action_handoff', 'schema':schema['entities'],
        'request_session_read':schema.get('request_session_read'),
        'database_design':schema['requirement_support'][rid],
        'capabilities':{key:{k:v for k,v in record.items() if k not in {'callers','status'}} for key,record in records.items()} or {'source_backend':True}}


def startup_references(output, registry):
    """Supply small stable landing points once, without dumping the application."""
    files = {}
    for relative in (registry,'backend/src/api/types.ts','backend/src/api/protected.ts','backend/src/api/endpoint.ts',
            'backend/src/auth/authorization.ts'):
        path = output / relative
        if not path.is_file():
            files[relative] = {'exists':False}
            continue
        source = path.read_text(encoding='utf-8-sig')
        files[relative] = {'exists':True,'content':source if len(source) <= 4000 else None,
            'content_omitted':len(source) > 4000}
    return files


def build_backend(arc_dir, pause=False, max_test_iterations=None, top_k=6, *, input_dir=None):
    output = arc_dir.parent.resolve()
    # Evidence publication only; this no longer supplies a preset identity platform.
    design_backend_foundation(output, arc_dir, pause=pause)
    tree, schema = load_context(arc_dir)
    raw = read_artifact(arc_dir,'requirements.json')
    console = DemoConsole(pause)
    console.show('Backend | UI work preparation', 'Assign shared page/action ownership using the completed database reviews.')
    ui_work = prepare_ui_work(arc_dir, input_dir or output, raw, tree, schema)
    insert_ir_path = arc_dir / 'db_insert_ir.json'
    startup_rows = read_artifact(arc_dir, insert_ir_path.name).get('rows', {}) if insert_ir_path.is_file() else {}
    obligations = tree.db_obligations['requirements']
    order = traversal(tree)
    readonly = {AGGREGATOR, ROOT, 'backend/src/api/endpoints.json', 'backend/src/server.ts',
        'backend/src/auth/bootstrap.ts', 'backend/src/auth/initialize.ts', 'backend/src/auth/password.ts'}
    # Older templates still implement initialization inside the auth runtime.
    auth_runtime = output / 'backend/src/auth/runtime.ts'
    if auth_runtime.is_file() and 'function initializeAuth(' in auth_runtime.read_text(encoding='utf-8-sig'):
        readonly.add('backend/src/auth/runtime.ts')
    groups = [{'id':'requirement-'+hashlib.sha256(rid.encode()).hexdigest()[:12],
        'owner':rid,'requirements':[rid]} for rid in order]
    for group in groups:
        group['registry'] = f"backend/src/api/modules/{group['id']}/register.ts"
    # Previously accepted shared owners may have been registered by an ancestor
    # in older outputs. Keep their code reachable without creating parent tasks.
    existing_groups = read_artifact(arc_dir,'backend_modules.json').get('groups',[]) if (arc_dir/'backend_modules.json').is_file() else []
    current_ids = {group['id'] for group in groups}
    retained_groups = [group for group in existing_groups if group.get('id') not in current_ids
        and isinstance(group.get('registry'),str) and (output/group['registry']).is_file()]
    if not publish_registries(output,[*retained_groups,*groups]):
        raise ValueError('Backend registrar could not connect to the actual application entrypoint')
    install_dependencies(output)
    checks = BackendChecks(output)
    cached = BackendCheckCache(output,checks)
    graph_path = arc_dir / 'backend_graph.json'
    graph = read_artifact(arc_dir,graph_path.name) if graph_path.is_file() else empty_graph()
    refresh_graph(graph,schema)
    mismatched = obligation_mismatches(graph, {rid: obligations[rid] for rid in order if rid in obligations})
    for rid in set(mismatched) | tree.database_design_errors.keys():
        graph['requirements'].pop(rid, None)
        graph['requirement_modules'].pop(rid, None)
    publish_graph(arc_dir,graph)
    report = {'mode':'source_implementation','architecture':'native_joint_backend_compile_only','acceptance_basis':'typecheck_and_build','status':'IMPLEMENTING',
        'requirements':{},'tests':{},'retrieval':{},'order':order,
        'ui_work':{'artifact':'ui_work.json','status':ui_work['status'],
            'unassigned':sum(not entry.get('owner') for entry in ui_work['entries'].values())}}
    previous = read_artifact(arc_dir,'backend_tdd.json') if (arc_dir/'backend_tdd.json').is_file() else {}
    resume = RequirementCheckpoints(arc_dir,'backend',raw,
        lambda rid: {**implementation_inputs(graph,schema,rid), 'ui_work':server_work_for(ui_work,rid),
            'action_capabilities':graph.get('action_capabilities', {}).get(rid, {})})
    reference_root = arc_dir/'source_context'
    for rid in tree.requirements:
        save_json(reference_root/evidence_filename(rid), requirement_context(tree,rid))
    references = {'references/context':reference_root}
    if (output/'reference').is_dir():
        references['references/source'] = output/'reference'
    accepted = []
    last_agent = None
    for rid, group in zip(order,groups):
        if rid in tree.database_design_errors:
            entry = report['requirements'][rid] = {'status':'DESIGNING','requirements':[rid]}
            with implementation_task(output,entry,console,'Backend design and implementation '+rid):
                raise RequirementSkipped(tree.database_design_errors[rid])
            save_json(arc_dir/'backend_tdd.json',report)
            continue
        database_design = tree.database_designs[rid]
        required = obligations[rid]
        reused = resume.reuse(rid)
        if reused:
            report['requirements'][rid] = reused
            accepted.append(rid)
            console.show('Backend | Reuse '+rid,'Accepted implementation and compilation inputs are unchanged; final compilation remains enabled.')
            continue
        entry = report['requirements'][rid] = {'status':'DESIGNING','requirements':[rid], 'acceptance_basis':'compilation'}
        query = '\n'.join([tree.requirements[rid]['name'],tree.requirements[rid]['description'],tree.concatenated_steps(rid)])
        retrieved = BackendRetriever().retrieve(query,required,graph,top_k)
        report['retrieval'][rid] = retrieved['matches']
        console.show('Backend retrieval | '+rid, json.dumps(retrieved['matches'],ensure_ascii=False))
        agent = None
        dependency_paths = ('backend/package.json','package-lock.json','npm-shrinkwrap.json','backend/package-lock.json')
        with implementation_task(output,entry,console,'Backend design and implementation '+rid,extra_paths=dependency_paths) as recovery:
            owners = [record['implementation'] for record in [*retrieved['apis'].values(),*retrieved['modules'].values(),*retrieved['caller_context'].values()]]
            provided_schema = requirement_schema(schema, rid)
            # Full schemas for this requirement only. Supporting tables remain
            # discoverable through retrieve_schema after choosing reuse candidates.
            landing = [group['registry'],'backend/src/api/types.ts',*owners,
                *[f'backend/src/db/tables/{name}.sql' for name in sorted(provided_schema)]]
            holder = {}
            def writable(path, _holder=holder):
                if _holder['agent'].phase!='implementation':
                    return False
                return path.startswith('backend/src/') and not path.startswith('backend/src/db/') and path not in (readonly | {SERVER, 'backend/src/api/endpoint.ts'})
            files = FileTools(output,['backend'],requirements=[rid],stage='backend',discovery=True,
                files=[p for p in landing if (output/p).is_file()],allow_write=writable,references=references)
            files.preferred_files = set(landing)
            files.defer_context_files = True
            def acceptance(agent):
                if agent.pending_dependencies:
                    install_dependencies(output)
                    agent.pending_dependencies = False
                typed = cached.run('typecheck',[])
                if typed['returncode']:
                    raise CheckFailure('Backend compilation failed',typed)
                built = checks.build()
                if built['returncode']:
                    raise CheckFailure('Backend build failed',built)
                initialized = cached.run('initialize_database',[])
                if initialized['returncode']:
                    raise CheckFailure('Database startup failed; inspect the current backend integration. If the completed DB artifacts cannot initialize, record the evidence and skip this requirement.',initialized)
                return {'typecheck':typed,'build':built,'database_initialization':initialized}
            draft_path = arc_dir/'backend_node_drafts'/(hashlib.sha256(rid.encode()).hexdigest()[:20]+'.json')
            agent = BackendBuildAgent(graph,schema,rid,files,acceptance,model=TextModel(json_mode=False),
                acceptance_fingerprint=cached.fingerprint,
                accepted_obligations={key: obligations[key] for key in accepted},
                persist=lambda value, _path=draft_path, _rid=rid:save_json(_path,{'requirement':_rid,'phase':'draft','graph':value}))
            agent.record_compiled = recovery.record_compiled
            holder['agent'] = agent
            context = source_context(tree,rid)
            context.pop('db_obligation',None)
            ancestors, parent = [], tree.parents.get(rid)
            while parent:
                ancestors.append({key:tree.requirements[parent][key] for key in ('id','name')})
                parent = tree.parents.get(parent)
            task = {'requirement':context, 'database_design':database_design,
                'ui_work':server_work_for(ui_work,rid),
                'module_context':list(reversed(ancestors)),
                'authorization_startup_rows':{key:startup_rows[key] for key in
                    database_design.get('authorization', {}).get('startup_rows', []) if key in startup_rows},
                'retrieved':retrieved, 'provided_schema':provided_schema,
                'schema_inventory':{name:{'description':entity['description'],'fields':list(entity['fields'])} for name,entity in schema['entities'].items()},
                'registry':group['registry'],
                'previous_failure':{key:previous.get('requirements',{}).get(rid,{}).get(key) for key in ('error','feedback','archive')}}
            if 'request_session_read' in schema:
                task['request_session_read'] = schema['request_session_read']
            from infrastructure.shared.project.authentication import contract
            task['template_auth'] = contract(output)
            task['landing_files'] = startup_references(output,group['registry'])
            for path,record in task['landing_files'].items():
                if isinstance(record.get('content'),str):
                    files.supplied_contents[path] = record['content']
            files.supplied_content_references = {path:'Initial landing_files['+path+'].content'
                for path,record in task['landing_files'].items() if isinstance(record.get('content'),str)}
            result = agent.run(task,console,max_test_iterations=max_test_iterations)
            entry.update(result)
            if not result.get('backend_disposition'):
                entry['implemented_capabilities'] = roots(agent.graph,rid)
        if entry['status']=='GREEN':
            graph = agent.graph
            refresh_graph(graph,schema)
            publish_graph(arc_dir,graph)
            accepted.append(rid)
            if agent.phase=='implementation':
                last_agent = agent
            resume.refresh_accepted(report['requirements'],lambda key:[])
        elif entry.get('rollback', {}).get('target') == 'best_runnable':
            graph = recovery.metadata
            publish_graph(arc_dir,graph)
        if agent is not None:
            agent.record_compiled = None
        save_json(arc_dir/'backend_tdd.json',report)
    built = None
    if accepted:
        built = checks.build()
        if built['returncode'] and last_agent is not None:
            last_agent.graph = deepcopy(graph)
            last_agent.accepted_obligations = {rid: obligations[rid] for rid in accepted}
            repair = report['integration_repair'] = {'status':'IMPLEMENTING','requirements':[last_agent.rid]}
            with implementation_task(output,repair,console,'Backend integration repair in retained node context',extra_paths=dependency_paths) as recovery:
                last_agent.record_compiled = recovery.record_compiled
                last_agent.repair_integration(built,console)
                graph = last_agent.graph
                refresh_graph(graph,schema)
                publish_graph(arc_dir,graph)
                repair['status']='GREEN'
            last_agent.record_compiled = None
            if repair.get('rollback', {}).get('target') == 'best_runnable':
                graph = recovery.metadata
                publish_graph(arc_dir,graph)
            built = last_agent.completed['checks']['build'] if repair['status']=='GREEN' else None
    verification = final_checks(console,
        typecheck=(lambda:cached.run('typecheck',[]),None),
        build=(lambda:built if built is not None else checks.build(),None),
        database_initialization=(lambda:cached.run('initialize_database',[]),None))
    if all(item['status']=='GREEN' for item in verification.values()):
        resume.refresh_accepted(report['requirements'],lambda rid:[])
    publish_graph(arc_dir,graph)
    report['check_cache'] = cached.stats
    report['usable_artifacts'] = {'backend_endpoints': all(
        verification[name]['status'] == 'GREEN' for name in ('typecheck', 'build', 'database_initialization'))}
    complete_report(report,report['requirements'].values(),verification)
    save_json(arc_dir/'backend_tdd.json',report)
    return report
