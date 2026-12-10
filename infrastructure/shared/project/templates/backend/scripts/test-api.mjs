// Each invocation owns its backend process, port and temporary database.
import { existsSync, mkdtempSync, readFileSync, readdirSync, rmSync } from "node:fs";
import { createRequire } from "node:module";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { spawn } from "node:child_process";
import { setTimeout as delay } from "node:timers/promises";

// The compiler can run its current harness against an older generated workspace.
const workspace = process.env.ARC_API_WORKSPACE;
const root = workspace ?? fileURLToPath(new URL("../../", import.meta.url));
function discover(directory, contracts = false) {
  const manifest = join(directory, "contract.json");
  if (contracts && existsSync(manifest)) {
    const { files } = JSON.parse(readFileSync(manifest, "utf8"));
    if (!Array.isArray(files) || files.some(file => typeof file !== "string" || !/^[^/\\]+\.test\.ts$/.test(file)))
      throw new Error(`Invalid contract suite files in ${manifest}`);
    return files.map(file => join(directory, file));
  }
  return readdirSync(directory, { withFileTypes: true }).flatMap(entry => {
    const path = join(directory, entry.name);
    if (entry.isDirectory()) return discover(path, contracts || entry.name === "contracts");
    if (!entry.name.endsWith(".test.ts")) return [];
    if (contracts && existsSync(join(directory, entry.name.slice(0, -8), "contract.json"))) return [];
    return [path];
  });
}
async function stop(child) {
  if (!child?.pid || child.exitCode !== null || child.signalCode !== null) return;
  const exited = new Promise(resolve => child.once("exit", resolve));
  child.kill("SIGTERM");
  await Promise.race([exited, delay(3000, undefined, { ref: false })]);
  if (child.exitCode === null && child.signalCode === null) {
    child.kill("SIGKILL");
    await exited;
  }
}

let backend, tests, directory, interrupted = false;
let backendOutput = "", backendError;
let phase = "runner";
const interrupt = () => {
  interrupted = true;
  void stop(tests);
  void stop(backend);
};
process.on("SIGINT", interrupt);
process.on("SIGTERM", interrupt);
try {
  const requested = process.argv.slice(2);
  const files = requested.length ? requested.map(path => resolve(root, path))
    : discover(join(root, "backend/tests")).sort();
  if (!files.length) throw new Error("No API tests found; run step 08 first.");
  directory = process.env.ARC_API_TEMP_DIR ?? mkdtempSync(join(tmpdir(), "arc-api-"));
  const database = join(directory, "app.db");
  const configuredDatabase = process.env.DATABASE_URL;
  const source = resolve(root, "backend", configuredDatabase ?? "data/app.db");
  if (configuredDatabase !== ":memory:" && (configuredDatabase !== undefined || existsSync(source))) {
    const Database = createRequire(join(root, "backend/package.json"))("better-sqlite3");
    const current = new Database(source, { readonly: true, fileMustExist: true });
    try { await current.backup(database); } finally { current.close(); }
  }
  if (interrupted) throw new Error("Backend HTTP checks interrupted");
  const env = { ...process.env, PORT: "0", DATABASE_URL: database, ARC_API_DB_FILE: database };
  phase = "startup";
  const entry = workspace ? ["backend/dist/server.js"] : ["--import", "tsx", "backend/src/server.ts"];
  backend = spawn(process.execPath, entry, {
    cwd: root, env, stdio: ["ignore", "pipe", "pipe"],
  });
  const record = data => { backendOutput = (backendOutput + data).slice(-12000); };
  backend.stdout.on("data", record);
  backend.stderr.on("data", record);
  backend.on("error", error => { backendError = error; });
  const backendClosed = new Promise(resolve => backend.once("close", resolve));
  let baseURL;
  const deadline = Date.now() + 30000;
  while (Date.now() < deadline) {
    if (interrupted) throw new Error("Backend HTTP checks interrupted");
    if (backendError) throw backendError;
    if (backend.exitCode !== null || backend.signalCode !== null) {
      await backendClosed;
      throw new Error(`Backend exited before readiness (${backend.exitCode ?? backend.signalCode})`);
    }
    const port = backendOutput.match(/^Application listening at http:\/\/localhost:(\d+)\s*$/m)?.[1];
    const response = port && await fetch(`http://127.0.0.1:${port}/api/health`, {
      signal: AbortSignal.timeout(1000),
    }).catch(() => null);
    if (response?.ok) { await response.arrayBuffer(); baseURL = `http://127.0.0.1:${port}`; break; }
    if (response) await response.arrayBuffer();
    await delay(100);
  }
  if (!baseURL) throw new Error("Backend did not become ready within 30 seconds");
  phase = "tests";
  tests = spawn(process.execPath, ["--import", "tsx", "--test", "--test-concurrency=1",
    "--test-reporter=tap", ...files], {
    cwd: root, env: { ...env, ARC_API_BASE_URL: baseURL }, stdio: "inherit",
  });
  const code = await new Promise((resolve, reject) => {
    tests.once("error", reject);
    tests.once("close", code => resolve(code ?? 1));
  });
  if (interrupted) throw new Error("Backend HTTP checks interrupted");
  if (backend.exitCode !== null || backend.signalCode !== null)
    throw new Error("Backend exited during HTTP tests");
  process.exitCode = code;
  if (code && backendOutput) console.error("BACKEND_LOG:\n" + backendOutput);
} catch (error) {
  const tag = phase === "startup" ? "BACKEND_STARTUP_ERROR"
    : phase === "tests" ? "BACKEND_RUNTIME_ERROR" : "BACKEND_RUNNER_ERROR";
  console.error(`${tag}: ${error.stack ?? String(error)}\n${backendOutput}`);
  process.exitCode = 1;
} finally {
  await stop(tests);
  await stop(backend);
  process.off("SIGINT", interrupt);
  process.off("SIGTERM", interrupt);
  if (directory && !process.env.ARC_API_TEMP_DIR)
    rmSync(directory, { recursive: true, force: true, maxRetries: 20, retryDelay: 100 });
}
