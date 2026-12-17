"""Task-local visual references and closed object schema checks."""
from infrastructure.shared.agent import AgentTool


def design_requirement(rid, source):
    """Present the same source steps and reviewed actions in both API design passes."""
    effects = source.get("step_db_obligations", {})
    steps = []
    for step in source.get("steps", []):
        sid = step["id"]
        steps.append({"id": sid, "scenario": step.get("scenario", {}).get("name", ""),
                      **{key: step.get(key, "") for key in ("Given", "When", "Then")},
                      **({"references": step["references"]} if step.get("references") else {}),
                      **({"obligation": effects[sid]} if sid in effects else {})})
    return {"id": rid, "name": source.get("name", ""),
            "description": source.get("source_description", source.get("description", "")),
            "steps": steps, **{key: source[key] for key in ("ancestor_context", "data_actions") if source.get(key)}}


def visual_tools(agent):
    records = {item["reference"]: item for item in agent.images}
    if not records:
        return []

    def read(reference):
        if reference not in records:
            raise ValueError("Choose a reference listed in visual_references")
        if reference in agent.sent_images:
            return {"already_attached": reference}
        agent.pending_images.append({**records[reference], "id": reference})
        return {"attached_after_tools": reference}

    return [AgentTool("read_field_image", "Inspect controls, displayed fields, form structure, required markers "
                      "or states when screenshots may clarify a needed operation or wire field. Use it to discover "
                      "candidate behavior, then corroborate with requirements, scenarios, source data or accepted "
                      "contracts. A screenshot alone cannot define hidden rules, persistence, authorization or an "
                      "API contract. Read before submitting a contract that depends on visual evidence.",
                      {"type": "object", "properties": {"reference": {"type": "string", "enum": list(records)}},
                       "required": ["reference"], "additionalProperties": False}, read)]


def check_required(schema, path):
    """Validate required arrays without treating open schemas or composition as closed."""
    if not isinstance(schema, dict):
        return
    required = schema.get("required", [])
    if (not isinstance(required, list) or not all(isinstance(k, str) for k in required)
            or len(set(required)) != len(required)):
        raise ValueError(f"{path}.required must be an array of distinct field names")
    properties = schema.get("properties", {})
    if not isinstance(properties, dict):
        raise ValueError(f"{path}.properties must be an object")
    if schema.get("additionalProperties") is False and not schema.get("patternProperties"):
        if missing := set(required) - properties.keys():
            raise ValueError(f"{path}.required names undeclared fields in a closed object: {sorted(missing)}")
    for key, field in properties.items():
        check_required(field, f"{path}.properties.{key}")
    check_required(schema.get("items"), f"{path}.items")
    for keyword in ("allOf", "oneOf", "anyOf"):
        variants = schema.get(keyword, [])
        if not isinstance(variants, list):
            raise ValueError(f"{path}.{keyword} must be an array of schemas")
        for i, branch in enumerate(variants):
            check_required(branch, f"{path}.{keyword}[{i}]")
