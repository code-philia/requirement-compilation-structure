"""Read-only planning for a continuation in the existing application workspace."""

from dataclasses import dataclass
from pathlib import Path

from infrastructure.pipeline.requirements import load_requirements
from infrastructure.stages.frontend.source_tests import SourceTests
from infrastructure.stages.requirements.images import build_image_catalog
from infrastructure.stages.requirements.tree import RequirementTree
from infrastructure.utils.files import read_artifact


REUSABLE = {"COMPLETE", "SKIPPED"}


@dataclass
class FrontendResume:
    compilation: dict
    requirements: dict
    pending: list[str]
    missing_triggers: list[str]
    finished: bool

    def describe(self) -> str:
        reused = sum(item["status"] in REUSABLE for item in self.requirements.values())
        lines = [f"Frontend resume: reuse {reused}, pending {len(self.pending)}"]
        if self.pending:
            lines.append("Implementation order: " + ", ".join(self.pending))
        if self.missing_triggers:
            lines.append("Missing trigger associations: " + ", ".join(self.missing_triggers))
        for name, stage in self.compilation["stages"].items():
            if name != "implement_frontend" and stage["status"] not in {"COMPLETE", "GREEN"}:
                lines.append(f"Retained {name}: {stage['status']}")
        if self.finished:
            lines.append("Frontend already completed. No work to run.")
        return "\n".join(lines)


def _artifact(arc_dir, filename, *mappings):
    data = read_artifact(arc_dir, filename)
    if not isinstance(data, dict) or any(not isinstance(data.get(key), dict) for key in mappings):
        raise ValueError(f"Invalid .arc/{filename}")
    return data


def _check_inputs(input_dir: Path, arc_dir: Path) -> list[str]:
    document = read_artifact(arc_dir, "requirements.json")
    if load_requirements(input_dir / "requirements.yaml") != document:
        raise ValueError("Input requirements.yaml does not match this workspace's .arc/requirements.json")
    leaves = RequirementTree(document).leaves
    images = build_image_catalog(document, input_dir)["images"]
    if images:
        cached = _artifact(arc_dir, "compressed_images.json")
        for image in images.values():
            record = cached.get(image["reference"], {})
            if not record.get("data") or record.get("sha256") != image["sha256"]:
                raise ValueError(f"Missing or changed screenshot: {image['reference']}")
    if (arc_dir / "frontend_source_tests.json").exists():
        previous = _artifact(arc_dir, "frontend_source_tests.json", "files")
        if SourceTests(input_dir, arc_dir.parent, leaves).files != previous["files"]:
            raise ValueError("Input tests differ from the original frontend test bundle")
    return leaves


def plan_frontend_resume(input_dir: Path, arc_dir: Path) -> FrontendResume:
    """Reject mismatched or incomplete workspaces before starting a run or writing logs."""
    output = arc_dir.parent
    compilation = _artifact(arc_dir, "compilation.json", "stages")
    stage = compilation["stages"].get("implement_frontend")
    if not stage or stage.get("status") == "BLOCKED":
        raise ValueError("The previous run did not reach frontend implementation")
    for layer in ("frontend", "backend"):
        if not (output / layer / "src").is_dir() or not (output / layer / "package.json").is_file():
            raise ValueError(f"Cannot resume without the existing {layer} workspace")
    leaves = _check_inputs(input_dir, arc_dir)
    _artifact(arc_dir, "db_schema.json")
    _artifact(arc_dir, "backend_design.json", "requirements")
    _artifact(arc_dir, "backend_implementation.json", "requirements")
    _artifact(arc_dir, "frontend_design.json")
    _artifact(arc_dir, "ui_primitives.json", "pages", "elements", "requirements")
    triggers = _artifact(arc_dir, "trigger_primitives.json", "triggers", "steps", "requirements")
    missing_triggers = [rid for rid in leaves if rid not in triggers["requirements"]]

    # Older runs could be interrupted before publishing the first leaf.
    if not (arc_dir / "frontend_implementation.json").exists() and stage["status"] in {"RUNNING", "INTERRUPTED"}:
        report = {"requirements": {}}
    else:
        report = _artifact(arc_dir, "frontend_implementation.json", "requirements")
    previous = report["requirements"]
    if previous.keys() - set(leaves):
        raise ValueError("Invalid or unrelated frontend implementation checkpoint")
    for rid, item in previous.items():
        if not isinstance(item, dict) or item.get("requirement_id", rid) != rid or not item.get("status"):
            raise ValueError(f"Invalid frontend checkpoint for {rid}")
        if item["status"] == "COMPLETE" and any(
                not (output / path).is_file() for path in item.get("changed_files", [])):
            item.update(status="REVALIDATION_REQUIRED", error="Previously implemented files are missing")
    pending = [rid for rid in leaves if previous.get(rid, {}).get("status") not in REUSABLE]
    finished = not pending and report.get("status") == "COMPLETE" and stage["status"] == "COMPLETE"
    return FrontendResume(compilation, previous, pending, missing_triggers, finished)
