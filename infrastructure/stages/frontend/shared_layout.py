"""Publish one route-aware entry for the accepted application layout."""

import json
import re

from infrastructure.utils.files import read_source, save_text


SHELL_COMPONENT = "frontend/src/components/AppShell.tsx"
LAYOUT_ENTRY = "frontend/src/app-layout.generated.tsx"
APPLICATION_IMPORT = re.compile(
    r'(?m)^(import\s*\{\s*Application\s*\}\s*from\s*)([\x27"])(\.\.?/)(application|app-layout\.generated)(?:\.[jt]sx?)?\2'
)

ENTRY_SOURCE = """// Compiled from ui_primitives.json. Edit AppShell.tsx to change shared UI.
import {{ matchRoutes, useLocation }} from 'react-router-dom';
import type {{ ComponentType, ReactNode }} from 'react';
import {{ Application as BusinessApplication }} from './application';
import * as navigation from './navigation';
{shell_import}

const designed = {designed};
const routes = (navigation as {{ appRoutes?: readonly {{ path: string; component: ComponentType }}[] }}).appRoutes ?? [];
const ApplicationContent: ComponentType<{{ hideDefaultNavigation?: boolean }}> = BusinessApplication;

export function Application() {{
  const {{ pathname }} = useLocation();
  const design = matchRoutes(designed, pathname)?.at(-1)?.route;
  const registered = matchRoutes([...routes], pathname)?.at(-1)?.route;
  // An existing alias for the same page component follows its canonical layout.
  const alias = registered?.component && routes.some(route => route.component === registered.component &&
    designed.some(page => page.shared && page.path === route.path));
  const shared = design?.shared ?? alias;
  if (shared && AppShell) {{
    return <AppShell><ApplicationContent hideDefaultNavigation /></AppShell>;
  }}
  return <ApplicationContent hideDefaultNavigation={{Boolean(AppShell)}} />;
}}
"""


def publish_shared_layout(output, ui):
    """Wire the current entry point while preserving auth, embedded routing and page registration."""
    root = ui["app_shell"]["root"]
    routes = {page["route"].split("?", 1)[0]: page.get("layout") == root for page in ui["pages"].values()}
    designed = [{"path": path, "shared": shared} for path, shared in routes.items()]
    shell_exists = (output / SHELL_COMPONENT).is_file()
    shell_import = ("import { AppShell } from './components/AppShell';" if shell_exists else
                    "const AppShell = undefined as ComponentType<{ children: ReactNode }> | undefined;")
    source = ENTRY_SOURCE.format(shell_import=shell_import,
                                 designed=json.dumps(designed, ensure_ascii=False, separators=(",", ":")))
    generated = output / LAYOUT_ENTRY
    if not generated.is_file() or read_source(generated) != source:
        save_text(generated, source)

    for relative in ("frontend/src/App.tsx", "frontend/src/auth/ApplicationRoot.tsx"):
        entry = output / relative
        if not entry.is_file():
            continue
        original = read_source(entry)
        revised, matches = APPLICATION_IMPORT.subn(
            lambda match: f"{match[1]}{match[2]}{match[3]}app-layout.generated{match[2]}", original)
        if not matches:
            continue
        if revised != original:
            save_text(entry, revised)
        return True
    return False
