"""Step 07 orchestration: retrieve pages, propose UI/data, parse, and publish.

All leaf requirements are designed before step 08 implements any UI. Reuse is
page-first: retrieval returns the corresponding UI/data subtree, not disconnected
components. Prompts and design records live in ui/design.py."""

import json

from infrastructure.stages.frontend.ui.design import INSTRUCTIONS, apply_proposal, empty_design, page_elements, normalize_design, page_context, UIResponseError, data_symbols
from infrastructure.stages.frontend.ui.proposals import INSTRUCTIONS as EXAMPLE_INSTRUCTIONS
from infrastructure.shared.rag.pages import PageRetriever
from infrastructure.utils.files import save_json
from infrastructure.shared.agent.proposals import propose_json
from infrastructure.shared.agent.tasks import TaskFailures
from infrastructure.stages.frontend.arco_knowledge import ComponentContextIndex, retrieve_components, record_retrieval, record_knowledge_reference
from infrastructure.stages.frontend.arco import DESIGN_INSTRUCTIONS, validate_components, stack_context
from infrastructure.stages.requirements.ui_evidence import UI_EVIDENCE_INSTRUCTIONS, validate_ui_mapping
from infrastructure.stages.requirements.images import read_compressed, attach_images


def bind_requirement_image_pages(design, requirement, rid):
    """Bind image-backed pages to the current requirement when the page hint is unambiguous."""
    owned = list(design["requirements"].get(rid, []))
    images = requirement.get("images", {})
    image_records = images.values() if isinstance(images, dict) else images
    for image in image_records:
        if not isinstance(image, dict):
            continue
        image_id, page_hint = image.get("id"), image.get("page")
        # The requirement's explicit page hint is authoritative. The model may
        # omit the redundant page.images entry when creating a new page.
        if page_hint in design["pages"]:
            page = design["pages"][page_hint]
            page.setdefault("images", [])
            if image_id not in page["images"]:
                page["images"].append(image_id)
            candidates = [page_hint]
        else:
            candidates = [pid for pid, page in design["pages"].items() if image_id in page.get("images", [])]
        if len(candidates) != 1:
            continue
        root = design["pages"][candidates[0]]["root"]
        if root in design["elements"]:
            if root not in owned:
                owned.append(root)
    design["requirements"][rid] = owned


def synthesize_ui(arc_dir, tree, images, contexts, model, console, top_k=3, max_attempts=10):
    """Design UI/data for all leaf requirements using page-first retrieval.

    Show existing/retrieved pages, ask for an incremental proposal, and feed
    response-consumption errors back for repair. Save accepted ui_design.json
    updates; implementation and browser tests belong to step 08."""
    design, retriever = empty_design(), PageRetriever()
    stored = read_compressed(arc_dir)
    design["frontend_stack"] = stack_context()
    record_knowledge_reference(arc_dir.parent)
    save_json(arc_dir / "frontend_stack.json", design["frontend_stack"])
    for rid in tree.requirements:
        if tree.children[rid]:
            design["requirements"][rid] = []
            for sid in tree.own_steps[rid]:
                design["steps"][sid] = []
            console.show(f"{rid} | Skip non-leaf UI/data analysis", "Only leaf requirements are analyzed. Organizational parents do not generate or inherit UI nodes.")
    failures = TaskFailures(arc_dir, "07_design_ui", console)
    save_json(arc_dir / "ui_design.json", design)
    for number, rid in enumerate(tree.leaves, 1):
        with failures.task(rid):
            requirement = contexts[rid]
            label = f"UI/data design {number}/{len(tree.leaves)} {rid}"
            console.show(label + " | 1. Requirement and steps", json.dumps(requirement, ensure_ascii=False, indent=2))
            console.show(label + " | 2. All Existing Pages", json.dumps(design["pages"], ensure_ascii=False, indent=2))
            retrieved = retriever.retrieve(requirement, design, top_k)
            console.show(label + " | 3. Retrieved page subtrees (RAG)", json.dumps(retrieved, ensure_ascii=False, indent=2))
            reuse_elements = {uid:node for page in retrieved["pages"].values() for uid,node in page["elements"].items()}
            components = retrieve_components(requirement,reuse_elements)
            record_retrieval(arc_dir,"07_design_ui",rid,components)
            request = {
                "component_knowledge":components,
                "frontend_stack": stack_context(),
                "requirement": requirement, "retrieved_pages": retrieved["pages"],
                "all_pages": {pid: {key: page[key] for key in ("name", "route", "root", "images")}
                    for pid, page in design["pages"].items() if pid in retrieved["pages"]},
            }
            attachments = attach_images(stored, requirement.get("images", {}))
            if attachments:
                request["_images"] = attachments
            def accept(proposal):
                try:
                    updated = apply_proposal(design, proposal, rid, tree)
                    validate_components(proposal["elements"])
                except (KeyError, TypeError, AttributeError) as error:
                    raise UIResponseError(error, proposal) from error
                bind_requirement_image_pages(updated, requirement, rid)
                validate_ui_mapping(updated,requirement.get("ui_evidence",{}),rid)
                for pid in proposal["pages"]:
                    console.show(label + f" | Page context {pid}", json.dumps(page_context(updated, pid), ensure_ascii=False, indent=2))
                return updated

            updated, proposal = propose_json(model, INSTRUCTIONS + "\n\n" + EXAMPLE_INSTRUCTIONS + DESIGN_INSTRUCTIONS + UI_EVIDENCE_INSTRUCTIONS,
                request, accept, console, label, max_attempts, context_index=ComponentContextIndex(lambda: {"page": design["pages"], "ui_element": design["elements"], "ui_data": data_symbols(design["elements"])},arc_dir,"07_design_ui",rid))
            console.show(label + " | 4. Incremental UI/data changes", json.dumps(proposal, ensure_ascii=False, indent=2))
            design = updated
            save_json(arc_dir / "ui_design.json", design)
            console.artifact("ui_design", design, label + " | Accepted UI")
    failures.finish()
    normalize_design(design, tree)
    save_json(arc_dir / "ui_design.json", design)
    console.show("UI/data design complete for ALL requirements", f"Saved {arc_dir / 'ui_design.json'}\nRun main.py --stage 08 for existence tests and UI implementation. Interactions belong to step 09.")
    return design
