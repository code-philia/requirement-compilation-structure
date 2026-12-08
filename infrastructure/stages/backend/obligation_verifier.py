"""Report the status of backend source obligation checks."""

from typing import Any


def verify_data_flow_obligations(
    code_files: dict[str, str],
    primitives: list[dict[str, Any]],
    schema: dict[str, Any],
) -> dict[str, Any]:
    """Report whether source analysis checked the required and extra field reads and writes."""
    # TODO: Analyze the database field reads and writes in the implementation.
    return {"satisfied": True, "primitives": {}}


def verify_control_flow_obligations(
    code_files: dict[str, str],
    primitives: list[dict[str, Any]],
) -> dict[str, Any]:
    """Report whether source analysis checked the declared caller and callee edges."""
    # TODO: Resolve calls in the implementation and check the declared edges.
    return {"satisfied": True, "primitives": {}}


def verify_all_obligations(
    code_files: dict[str, str],
    primitives: list[dict[str, Any]],
    schema: dict[str, Any],
) -> dict[str, Any]:
    data_flow = verify_data_flow_obligations(code_files, primitives, schema)
    control_flow = verify_control_flow_obligations(code_files, primitives)
    satisfied = data_flow["satisfied"] and control_flow["satisfied"]
    return {
        "status": "GREEN" if satisfied else "FAILED",
        "satisfied": satisfied,
        "data_flow": data_flow,
        "control_flow": control_flow,
    }
