"""Prepare the shared UI assignments before the backend leaf traversal."""

from pathlib import Path

from infrastructure.shared.agent import AgentTool, BaseAgent
from infrastructure.shared.agent.outlines import fingerprint
from infrastructure.shared.models.streaming import IncompleteModelStreamError
from infrastructure.shared.models.text import ModelRequestError
from infrastructure.stages.requirements.images import requirement_nodes, attach_images
from infrastructure.stages.requirements.ui_evidence import compile_ui_evidence, ui_context
from infrastructure.stages.requirements.ui_work import ARTIFACT, apply_assignments, build_inventory, load_work
from infrastructure.utils.files import read_artifact, save_json


STRING = {'type':'string'}
STRINGS = {'type':'array','items':STRING}
ASSIGNMENT = {'type':'object','properties':{
    'id':STRING, 'owner':STRING, 'kind':{'type':'string','enum':['menu','page','action']},
    'label':STRING, 'source_refs':STRINGS, 'actions':STRINGS, 'server_actions':STRINGS,
    'menu_path':{**STRINGS, 'description':'Exact source menu breadcrumb for a prose-only menu entry. Observed paths are compiler-owned.'},
    'server_owners':{'type':'object','additionalProperties':STRING,
        'description':'For a server action owned by a different reviewed leaf, map its exact text to that leaf ID.'},
    'shared_shell':{'type':'boolean','description':'Explicit shared shell/navigation work that should precede business pages.'}},
    'required':['id','owner','kind','label','source_refs','actions','server_actions'], 'additionalProperties':False}


class UiWorkPlanner(BaseAgent):
    def __init__(self, inventory, raw, evidence, visuals, support, stored):
        super().__init__(json_mode=False)
        self.inventory, self.evidence, self.visuals, self.support = inventory, evidence, visuals, support
        self.stored = stored
        self.nodes = {node['id']:node for node in requirement_nodes(raw)}
        self.finished = False

    def build_system_prompt(self):
        return '''Allocate source-required menus, pages and actions to existing leaves
before backend implementation starts. Reuse observed entry IDs. Add source:<stable-id>
for genuine source-required work only described in prose or scenarios. Keep menu,
route and page-local actions distinct. Use linked captures, scenarios and exact
source refs, leaving unresolved ownership open. Query selected nodes/pages only when
needed. A navigation item or button label alone does not prove a business operation.
Only the observed menu tree or explicit source prose about menu placement establishes
a menu item. Requirement headings and addressable editors/details do not establish
another menu level. Internal pages retain the selection of their owning menu.
For prose-only menu work cite the exact source node/step that describes the menu and
record its menu_path if known. Keep observed menu paths unchanged.

Record actions and the subset that needs server behavior. The published database
design, startup data, data_actions and obligations are already complete and read-only.
Include row commands, required form options and state transitions described inside a
shared page. Record opening a form separately from submitting a mutation.
Keep ownership of persistent behavior aligned with the reviewed leaf. A page owner
may consume an action belonging to another leaf via a shared API. Use server_owners
for those actions (unlisted actions default to the page owner). Do not move or expand
database effects to match menu ownership. Do not hide a source-required action
because an effect appears missing: identify it with evidence so the owning stage can
report a concrete gap. Do not request database revisions, invent grants, or design the
UI/API in detail. Set shared_shell only for explicit common shell and entry work.
Use assign_ui_work in compact batches, then finish_ui_work.'''

    def build_tools(self):
        return [
            AgentTool('read_ui_scope', 'Read selected requirement prose, scenarios, linked UI evidence and reviewed data decisions. Linked reference screenshots arrive as images in the next message.',
                {'type':'object','properties':{'ids':STRINGS},'required':['ids'],'additionalProperties':False}, self.read_scope),
            AgentTool('assign_ui_work', 'Assign observed entries and source-backed actions to existing leaves.',
                {'type':'object','properties':{'assignments':{'type':'array','items':ASSIGNMENT}},
                    'required':['assignments'],'additionalProperties':False}, self.assign),
            AgentTool('finish_ui_work', 'Finish shared assignment; leave uncertain entries open.',
                {'type':'object','properties':{},'additionalProperties':False}, self.finish)]

    def read_scope(self, ids):
        selected = {}
        for rid in list(dict.fromkeys(ids))[:8]:
            node = self.nodes.get(rid)
            if not node:
                continue
            description = node.get('description', {})
            references = [item.get('reference') for field in ('ui','image')
                for item in (description.get(field) or []) if isinstance(item, dict)] if isinstance(description, dict) else []
            self.pending_images.extend(attach_images(self.stored, [{'reference':ref} for ref in references]))
            selected[rid] = {'requirement':{key:value for key,value in node.items() if key not in {'data','children'}},
                'ui':ui_context(self.evidence, rid),
                'visuals':{ref:self.visuals[ref] for ref in references if ref in self.visuals},
                'database_review':self.support.get(rid, {})}
        return selected

    def assign(self, assignments):
        return {'diagnostics':apply_assignments(self.inventory, assignments)}

    def finish(self):
        self.finished = True
        return {'status':'COMPLETE'}

    def run(self, input):
        self.start(input)
        for _ in range(8):
            message = self.step()
            self.execute_tools(message)
            if self.finished:
                return True
            if not message.tool_calls:
                break
        return False


def prepare_ui_work(arc_dir, input_dir, raw, tree, schema):
    evidence_note = None
    try:
        evidence = compile_ui_evidence(raw, Path(input_dir))
    except (OSError, ValueError, KeyError, TypeError) as error:
        evidence, evidence_note = {}, str(error)
    inventory = build_inventory(raw, evidence)
    if evidence_note:
        inventory['inventory_note'] = evidence_note
    stored = read_artifact(arc_dir, 'compressed_images.json') if (arc_dir/'compressed_images.json').is_file() else {}
    visuals = {ref:{key:value for key,value in item.items() if key != 'data'} for ref,item in stored.items() if isinstance(item, dict)}
    support = schema.get('requirement_support', {})
    digest = fingerprint({'version':2, 'source':raw, 'ui':evidence.get('source_hashes', {}),
        'inventory':inventory, 'visuals':visuals, 'database_reviews':support})
    previous = load_work(arc_dir)
    if previous.get('input_sha256') == digest and previous.get('status') == 'complete':
        return previous
    planner = None
    try:
        planner = UiWorkPlanner(inventory, raw, evidence, visuals, support, stored)
        complete = planner.run({'inventory':inventory, 'source_index':[
            {'id':rid, 'name':node['name'], 'parent':tree.parents.get(rid),
                'data_actions':support.get(rid, {}).get('data_actions', [])}
            for rid,node in tree.requirements.items()]})
    except (ValueError, ModelRequestError, IncompleteModelStreamError) as error:
        complete = False
        inventory['planning_note'] = f'{type(error).__name__}: optional UI assignment ended; retained available evidence.'
    finally:
        if planner is not None:
            planner.model.client.close()
    if not complete:
        inventory.setdefault('planning_note', 'UI assignment ended before completion; unassigned entries remain open.')
    inventory.update(input_sha256=digest, status='complete' if complete else 'partial', producer='design_backend')
    save_json(arc_dir/ARTIFACT, inventory)
    return inventory
