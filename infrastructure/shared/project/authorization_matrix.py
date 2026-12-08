"""Publish the optional source authorization layer in the generated backend."""

import json
from pathlib import Path

from infrastructure.utils.files import save_text


MATRIX_MODULE = "backend/src/auth/authorization-matrix.generated.ts"
MATRIX_DATA = "backend/src/auth/authorization-data.generated.ts"
MATRIX_FILES = frozenset({MATRIX_MODULE, MATRIX_DATA})
GENERATED = "// Generated from reference/authorization by ARC.\n"


def catalog_global_roles(catalog):
    """Resolve the explicit full-access declaration used by source catalogs."""
    return [entry["id"] for entry in catalog["roles"]
            if str(entry.get("description", "")).strip().rstrip("。.") == "全部资源的全部操作"]


def publish_authorization_matrix(output, authorization):
    output = Path(output)
    if not authorization:
        for relative in MATRIX_FILES:
            target = output / relative
            if target.is_file() and target.read_text(encoding="utf-8").startswith(GENERATED):
                target.unlink()
        return
    protocol = output / "backend/src/auth/authorization.ts"
    if not protocol.is_file():
        template = Path(__file__).with_name("predefined_login") / "backend/src/auth/authorization.ts"
        save_text(protocol, template.read_text(encoding="utf-8"))
    catalog = authorization["catalog"]
    data = {
        "roles": [entry["id"] for entry in catalog["roles"]],
        "resources": [entry["id"] for entry in catalog["resources"]],
        "actions": [entry["id"] for entry in catalog["actions"]],
        "units": [entry["id"] for entry in catalog["units"]],
        "policies": authorization["policies"],
        "hierarchy": authorization["hierarchy"],
        "memberships": authorization.get("memberships", []),
        "globalRoles": catalog_global_roles(catalog),
    }
    save_text(output / MATRIX_DATA, GENERATED + "export const authorizationData = "
              + json.dumps(data, ensure_ascii=False, indent=2) + " as const;\n")
    template = Path(__file__).with_suffix(".ts").read_text(encoding="utf-8")
    save_text(output / MATRIX_MODULE, GENERATED + template)
