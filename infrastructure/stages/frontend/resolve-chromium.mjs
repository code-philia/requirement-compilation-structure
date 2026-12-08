import { spawnSync } from "node:child_process";
import { accessSync, constants, readdirSync, statSync } from "node:fs";
import { homedir } from "node:os";
import { delimiter, join, resolve } from "node:path";
import { pathToFileURL } from "node:url";
import { chromium } from "@playwright/test";

function isChromium(path) {
  try {
    if (!statSync(path).isFile()) return false;
    accessSync(path, constants.X_OK);
  } catch {
    return false;
  }
  // Chrome can open a window for --version on Windows.
  if (process.platform === "win32") return true;
  const result = spawnSync(path, ["--version"], { encoding: "utf8", timeout: 3000, windowsHide: true });
  return result.status === 0;
}

function* cachedBrowsers(root) {
  let entries;
  try {
    entries = readdirSync(root);
  } catch {
    return;
  }
  for (const revision of entries.filter(name => /^chromium-\d+$/.test(name))
    .sort((a, b) => Number(b.slice(9)) - Number(a.slice(9)))) {
    const directory = join(root, revision);
    const files = process.platform === "win32" ? ["chrome-win64/chrome.exe", "chrome-win/chrome.exe"]
      : process.platform === "darwin" ? ["chrome-mac-arm64/Google Chrome for Testing.app/Contents/MacOS/Google Chrome for Testing",
        "chrome-mac-x64/Google Chrome for Testing.app/Contents/MacOS/Google Chrome for Testing",
        "chrome-mac/Chromium.app/Contents/MacOS/Chromium"]
      : ["chrome-linux64/chrome", "chrome-linux/chrome"];
    for (const file of files) yield join(directory, file);
  }
}

export function findChromium() {
  const env = process.env;
  const home = homedir();
  const defaultCache = process.platform === "win32" ? join(env.LOCALAPPDATA || join(home, "AppData/Local"), "ms-playwright")
    : process.platform === "darwin" ? join(home, "Library/Caches/ms-playwright")
    : join(env.XDG_CACHE_HOME || join(home, ".cache"), "ms-playwright");
  const names = process.platform === "win32" ? ["chrome.exe", "chromium.exe"]
    : ["chromium", "chromium-browser", "google-chrome", "google-chrome-stable"];
  const system = process.platform === "win32" ? [env.ProgramFiles, env["ProgramFiles(x86)"], env.LOCALAPPDATA]
    .filter(Boolean).map(root => join(root, "Google/Chrome/Application/chrome.exe"))
    : process.platform === "darwin" ? ["/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
      "/Applications/Chromium.app/Contents/MacOS/Chromium"] : [];

  function* candidates() {
    yield chromium.executablePath();
    for (const dir of (env.PATH ?? "").split(delimiter).filter(Boolean)) {
      for (const name of names) yield join(dir, name);
    }
    yield* system;
    if (env.PLAYWRIGHT_BROWSERS_PATH && env.PLAYWRIGHT_BROWSERS_PATH !== "0") {
      yield* cachedBrowsers(resolve(env.INIT_CWD || process.cwd(), env.PLAYWRIGHT_BROWSERS_PATH));
    }
    yield* cachedBrowsers(defaultCache);
  }

  const seen = new Set();
  for (const candidate of candidates()) {
    if (seen.has(candidate)) continue;
    seen.add(candidate);
    if (isChromium(candidate)) return candidate;
  }
}

if (process.argv[1] && import.meta.url === pathToFileURL(resolve(process.argv[1])).href) {
  console.log(JSON.stringify(findChromium() ?? null));
}
