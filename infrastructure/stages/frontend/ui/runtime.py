"""Prepare frontend build tools and the presentation-test adapter.

Business routes, events, state and component bindings are model-owned; template session routing is shared infrastructure.
"""

import json
from pathlib import Path
import re

from infrastructure.shared.project.initialize import enable_import_case_checks
from infrastructure.utils.files import save_text
from infrastructure.stages.frontend.arco import configure_arco
from infrastructure.stages.frontend.browser import publish_chromium_resolver

PLAYWRIGHT_VERSION = "1.64.1"
APPLICATION_ENTRYPOINTS = ("frontend/src/main.tsx", "frontend/src/App.tsx", "frontend/src/application.tsx", "frontend/src/pages/HomePage.tsx", "frontend/src/public-routes.tsx", "frontend/src/auth-options.ts")

UI_RUNTIME = '''// Presentation-test adapter only; application behavior is implemented by the model.

declare global {
  interface Window {
    __ARC_UI_TEST_DATA__?: { page: string; data: Record<string, unknown> };
    __ARC_UI_DATA__?: { page: string; data: Readonly<Record<string, unknown>> };
  }
}

export function isPresentationTest(page?: string): boolean {
  const development = (import.meta as ImportMeta & { env: { DEV: boolean } }).env.DEV;
  const testData = development ? window.__ARC_UI_TEST_DATA__ : undefined;
  return Boolean(testData && (page === undefined || testData.page === page));
}

export function presentationData(page: string, state: Record<string, unknown>) {
  const development = (import.meta as ImportMeta & { env: { DEV: boolean } }).env.DEV;
  const testData = development ? window.__ARC_UI_TEST_DATA__ : undefined;
  // A shell rerender must not replace the child page selected by the display suite.
  if (development && (!testData || testData.page === page)) window.__ARC_UI_DATA__ = { page, data: state };
  return testData?.page === page ? { ...state, ...testData.data } : state;
}
'''

PLAYWRIGHT_CONFIG = '''// Compiler-owned UI existence tests. No backend is started at this stage.
import { defineConfig } from "@playwright/test";
import { findChromium } from "./scripts/resolve-chromium.mjs";

const port = Number(process.env.ARC_UI_PORT ?? "4173");
const baseURL = `http://127.0.0.1:${port}`;

export default defineConfig({
  testDir: "./tests/ui",
  outputDir: "./test-results/ui",
  workers: 1,
  retries: 0,
  forbidOnly: true,
  timeout: 20000,
  expect: { timeout: 4000 },
  reporter: "json",
  use: { baseURL, browserName: "chromium", headless: true,
    launchOptions: { executablePath: findChromium() },
    trace: "retain-on-failure", screenshot: "only-on-failure" },
  webServer: {
    command: `node ../node_modules/vite/bin/vite.js --host 127.0.0.1 --port ${port} --strictPort`,
    url: baseURL, reuseExistingServer: false, timeout: 600000,
  },
});
'''


def configure_tailwind(output: Path) -> None:
    """Enable Tailwind for existing initialized projects without replacing page code."""
    package_path = output / "frontend/package.json"
    package = json.loads(package_path.read_text(encoding="utf-8-sig"))
    dependencies = package.setdefault("devDependencies", {})
    for name in ("tailwindcss", "@tailwindcss/vite"):
        dependencies.setdefault(name, "^4.0.0")
    configuration = output / "frontend/vite.config.ts"
    source = configuration.read_text(encoding="utf-8-sig")
    if "@tailwindcss/vite" not in source:
        if "plugins: [react()]" not in source:
            raise ValueError("Enable @tailwindcss/vite in the custom frontend/vite.config.ts first")
        source = 'import tailwindcss from "@tailwindcss/vite";\n' + source.replace(
            "plugins: [react()]", "plugins: [react(), tailwindcss()]")
    stylesheet = output / "frontend/src/style.css"
    styles = stylesheet.read_text(encoding="utf-8-sig") if stylesheet.is_file() else ""
    # Remove only the original scaffold's global card layout; retain page styles.
    legacy = ('body { margin: 0; font-family: system-ui, sans-serif; color: #172033; background: #f4f6fa; }\n'
        'main { max-width: 48rem; margin: 5rem auto; padding: 2rem; background: white; border-radius: 1rem; }\n')
    if styles.startswith(legacy):
        styles = styles[len(legacy):]
    # Arco owns control styling; omit Tailwind preflight to avoid resetting its buttons/forms.
    styles = re.sub(r'(?m)^[ \t]*@import\s+[\'"]tailwindcss[\'"]\s*;[ \t]*(?:\r?\n)?', '', styles)
    if 'tailwindcss/theme.css' not in styles:
        styles = '@layer theme, base, components, utilities;\n@import "tailwindcss/theme.css" layer(theme);\n@import "tailwindcss/utilities.css" layer(utilities);\n' + styles
    save_text(package_path, json.dumps(package, indent=2) + "\n")
    save_text(configuration, source)
    save_text(stylesheet, styles)


def prepare_frontend(output: Path) -> None:
    """Prepare build and test infrastructure without generating application behavior."""
    for relative in ("package.json", "frontend/package.json", "frontend/src/main.tsx", "frontend/tsconfig.json", "frontend/vite.config.ts"):
        if not (output / relative).is_file():
            raise ValueError(f"Missing {relative}; run main.py --stage project_initialization first")
    from infrastructure.shared.project.authentication import contract
    project = Path(__file__).resolve().parents[3] / 'shared/project'
    template = project / 'templates/frontend/src'
    if contract(output)["enabled"] and not (output / 'frontend/src/auth/RegisterPage.tsx').is_file():
        registration = project / 'predefined_login/frontend/src/auth/RegisterPage.tsx'
        save_text(output / 'frontend/src/auth/RegisterPage.tsx', registration.read_text())
    for name in ('menu-target.ts', 'menu-selection.ts'):
        target = output / 'frontend/src' / name
        if not target.is_file():
            save_text(target, (template / name).read_text())
    accessibility = template / 'components/accessibility.tsx'
    save_text(output / 'frontend/src/components/accessibility.tsx', accessibility.read_text())
    configure_arco(output)
    configure_tailwind(output)
    enable_import_case_checks(output, "frontend")
    path = output / "package.json"
    package = json.loads(path.read_text(encoding="utf-8-sig"))
    dependencies = package.setdefault("devDependencies", {})
    dependencies.setdefault("@playwright/test", PLAYWRIGHT_VERSION)
    package.setdefault("scripts", {})["test:ui"] = "playwright test --config frontend/playwright.ui.config.ts"
    save_text(path, json.dumps(package, indent=2) + "\n")
    publish_chromium_resolver(output)
    save_text(output / "frontend/playwright.ui.config.ts", PLAYWRIGHT_CONFIG)
    adapter = output / "frontend/src/ui-runtime.ts"
    # Already accepted pages depend on this module. Stage preparation must never
    # replace its public interface beneath those pages.
    if not adapter.is_file():
        save_text(adapter, UI_RUNTIME)
