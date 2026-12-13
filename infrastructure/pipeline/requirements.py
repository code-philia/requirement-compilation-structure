"""Load and validate the requirement tree."""

from pathlib import Path

import yaml

from infrastructure.stages.requirements.tree import RequirementTree


def load_requirements(path: Path) -> dict:
    """Load YAML and validate its requirement/scenario/step IDs."""
    if not path.is_file():
        raise ValueError(f"Requirements file not found: {path}")
    try:
        root = yaml.safe_load(path.read_text(encoding="utf-8-sig"))
    except yaml.YAMLError as error:
        raise ValueError(f"Invalid requirements.yaml: {error}") from error
    if not isinstance(root, dict):
        raise ValueError("The requirements YAML root must be an object")
    seen = {"requirement": set(), "scenario": set(), "step": set()}

    def identify(record, kind):
        if not isinstance(record, dict):
            raise ValueError(f"Each {kind} must be an object")
        identifier = record.get("id")
        if not isinstance(identifier, str) or not identifier.strip():
            raise ValueError(f"Each {kind} requires a nonempty string ID")
        if identifier in seen[kind]:
            raise ValueError(f"Duplicate {kind} ID: {identifier}")
        seen[kind].add(identifier)

    def collection(record, key):
        value = record.get(key, [])
        if not isinstance(value, list):
            raise ValueError(f"{record.get('id')}: {key} must be a list")
        return value

    def validate(node):
        identify(node, "requirement")
        description = node.get("description", "")
        if not isinstance(description, (str, dict)):
            raise ValueError(f"{node['id']}: description must be text or an object")
        if isinstance(description, dict) and not isinstance(description.get("text", ""), str):
            raise ValueError(f"{node['id']}: description.text must be a string")
        for scenario in collection(node, "scenarios"):
            identify(scenario, "scenario")
            for step in collection(scenario, "steps"):
                identify(step, "step")
                for key in ("Given", "When", "Then"):
                    if not isinstance(step.get(key, step.get(key.lower())), str):
                        raise ValueError(f"{step['id']}: {key} must be a string")
        for child in collection(node, "children"):
            validate(child)

    validate(root)
    RequirementTree(root)
    return root


def login_mode(root: dict, override: bool | None = None) -> bool:
    """Keep the versioned bundle default. Plain requirement trees own their authentication."""
    if override is None:
        override = root.get("predefined_login", "spec_version" in root)
    if not isinstance(override, bool):
        raise ValueError("requirements.predefined_login must be true or false")
    return override
