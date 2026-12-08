"""Step 00: initialize the workspace, parse requirements.yaml and compress referenced screenshots."""

import json
from pathlib import Path
import shutil

from infrastructure.pipeline.requirements import load_requirements
from infrastructure.stages.requirements.images import build_image_catalog, compress_references
from infrastructure.utils.files import save_json, save_text
from infrastructure.utils.presentation.console import DemoConsole
from infrastructure.shared.project.initialize import DEFAULT_STACK, initialize_project
from infrastructure.shared.debugging_integration import get_debug_session


def project_initialization(input_dir: Path, output_dir: Path, pause: bool = False, stack: str = DEFAULT_STACK,
                           port: int = 3000, *, predefined_login: bool | None = None) -> list[str]:
    input_dir = input_dir.resolve()
    output_dir = output_dir.resolve()
    # Parse before touching the workspace so invalid requirements or images fail early.
    requirements = load_requirements(input_dir / "requirements.yaml")
    from infrastructure.shared.project.authentication import ensure_login_mode, publish
    if predefined_login is None:
        predefined_login = requirements.get("predefined_login", True)
    if not isinstance(predefined_login, bool):
        raise ValueError("requirements.predefined_login must be true or false")
    ensure_login_mode(output_dir, predefined_login)
    catalog = build_image_catalog(requirements, input_dir)
    try:
        text = json.dumps(requirements, ensure_ascii=False, indent=2, allow_nan=False)
    except (TypeError, ValueError) as error:
        raise ValueError(f"Cannot convert requirement fields to JSON: {error}") from error
    if input_dir != output_dir:
        if output_dir.is_relative_to(input_dir):
            raise ValueError("Output directory must not be inside the requirements directory")
        shutil.copytree(input_dir, output_dir, dirs_exist_ok=True, ignore=shutil.ignore_patterns("tests"))
    # Git repository initialization is now handled by DebugSession in compiler.py
    # initialize_repository(output_dir)  # Removed - debugging module handles this
    created = initialize_project(output_dir, stack, port, predefined_login=predefined_login)
    created.extend(publish(output_dir, requirements, enabled=predefined_login))
    arc_dir = output_dir / ".arc"
    arc_dir.mkdir(parents=True, exist_ok=True)
    save_text(arc_dir / "requirements.json", text + "\n")
    save_json(arc_dir / "compressed_images.json", compress_references(catalog, input_dir))
    created.extend([".arc/requirements.json", ".arc/compressed_images.json"])
    # Use debugging module checkpoint
    debug_session = get_debug_session()
    if debug_session:
        debug_session.checkpoint(
            "[project_initialization] project: Publish application scaffold",
            stage="project_initialization", task="project", action="Publish application scaffold",
            stack=stack, port=port, created_files=created
        )
    DemoConsole(pause).show(
        f"Project initialization | {stack}",
        "\n".join(created) or "Project files already exist; no files replaced.",
    )
    print(f"Project initialized: {output_dir}", flush=True)
    return created
