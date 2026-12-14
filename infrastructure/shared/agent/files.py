"""Source discovery and ownership, independent of model file tools."""

from pathlib import Path
import os

from infrastructure.shared.project.authorization_matrix import MATRIX_FILES


TEMPLATES = Path(__file__).resolve().parents[1] / "project/templates"

SHARED_SOURCES = {"backend/src/api/register.ts", "backend/src/app.ts", "backend/src/server.ts", "backend/src/auth-extensions.ts",
    "frontend/src/main.tsx", "frontend/src/App.tsx", "frontend/src/ui-api.ts"}

EXCLUDED = {"node_modules", ".git", ".arc", "dist", "build", "coverage", "__pycache__", ".venv"}


def source_paths(output: Path, root: str) -> list[str]:
    """List text files in scope without walking dependencies or build directories."""
    result = []
    private_runtime = output / "backend/data"
    for directory, folders, filenames in os.walk(output / root, followlinks=False):
        if Path(directory).is_relative_to(private_runtime):
            folders.clear()
            continue
        folders[:] = [name for name in folders if name not in EXCLUDED and not name.startswith(".")
            and not (Path(directory) / name).is_symlink()]
        for name in filenames:
            path = Path(directory) / name
            if name.startswith(".") or path.is_symlink():
                continue
            if path.suffix in {".ts", ".tsx", ".js", ".jsx", ".css", ".json", ".html", ".sql", ".md", ".csv", ".conf", ".xml", ".mmd", ".mermaid", ".yaml", ".yml"}:
                result.append(path.relative_to(output).as_posix())
    return sorted(result)


def unchanged_placeholder(relative, content):
    """Only an explicitly replaceable, pristine compiler template is a placeholder."""
    if not content.startswith("// Replace this placeholder "):
        return False
    template = TEMPLATES / relative
    return template.is_file() and template.read_text(encoding="utf-8") == content


def editable_application_path(output, relative):
    """One ownership rule for existing and newly created application helpers."""
    if relative in MATRIX_FILES:
        return False
    templates = TEMPLATES
    login_templates = templates.with_name("predefined_login")
    if (output / "backend/src/platform/settings.ts").is_file() and (
        relative.startswith("backend/src/platform/") or relative in {
            "backend/src/app.ts", "backend/src/server.ts", "backend/src/api/types.ts",
            "backend/src/db/initialize.ts", "backend/src/db/seed.ts"}):
        return False
    if relative.startswith("frontend/src/"):
        return relative not in {"frontend/src/ui-runtime.ts", "frontend/src/design-system.tsx",
                                "frontend/src/components/accessibility.tsx", "frontend/src/app-layout.generated.tsx"}
    if relative.startswith("backend/src/"):
        return (relative in SHARED_SOURCES or relative.startswith('backend/src/auth/') or (
            not (templates / relative).is_file() and not (login_templates / relative).is_file()
            and not relative.startswith("backend/src/db/")))
    return (relative.startswith(("backend/tests/", "frontend/tests/"))
        and relative.endswith((".test.ts", ".spec.ts"))
        and not relative.startswith("backend/tests/contracts/")
        and "/tests/e2e/acceptance/" not in relative and not (templates / relative).is_file())
