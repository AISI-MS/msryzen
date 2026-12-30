import {
  execFile as nodeExecFile,
  spawn as nodeSpawn,
  type ChildProcess,
} from "node:child_process";
import fs from "node:fs";
import path from "node:path";
import { ensureDataDirs, type DesktopPaths } from "./paths";
import { resolveWindowsPowerShell } from "./preflight";

export interface ActiveBackgroundRun {
  runId: string;
  tool: string;
  workspaceId: string;
}

export interface CancelRunResult {
  runId: string;
  workspaceId: string;
  ok: boolean;
}

export interface StopBackendOptions {
  preserveDetachedWorkers: boolean;
}

export type CloseDialogChoice = "keep-background" | "cancel-all" | "stay-open";

export type CloseDecision =
  | { action: "quit"; preserveDetachedWorkers: boolean; cancelRuns: boolean }
  | { action: "stay" }
  | { action: "prompt" };

export interface ActiveRunsInspection {
  runs: ActiveBackgroundRun[];
  inspectionFailed: boolean;
}

export type BackendExecFileFn = (
  file: string,
  args: string[],
  options?: {
    cwd?: string;
    env?: NodeJS.ProcessEnv;
    timeout?: number;
    maxBuffer?: number;
    windowsHide?: boolean;
  },
) => Promise<{ stdout: string; stderr: string }>;

export interface BackendSupervisorOptions {
  paths: DesktopPaths;
  port: number;
  gitBashPath: string | null;
  onStatus?: (message: string) => void;
  platform?: NodeJS.Platform;
  env?: NodeJS.ProcessEnv;
  readyTimeoutMs?: number;
  pollIntervalMs?: number;
  fetchImpl?: typeof fetch;
  spawnImpl?: typeof nodeSpawn;
  execFileImpl?: BackendExecFileFn;
}

const DEFAULT_READY_TIMEOUT_MS = 90_000;
const DEFAULT_POLL_INTERVAL_MS = 150;
const HTTP_TIMEOUT_MS = 3_000;
const DEFAULT_EXPOSE_HEADERS = [
  "x-pagination-total",
  "x-pagination-next",
  "content-location",
  "location",
  "deprecation",
  "link",
];
const CANCEL_TIMEOUT_MS = 5_000;
const STOP_WAIT_MS = 5_000;
const PS_TIMEOUT_MS = 15_000;
const PS_MAX_BUFFER_BYTES = 8 * 1024 * 1024;
const ACTIVE_RUN_STATUSES = new Set(["running", "pending"]);
const WORKER_PATTERN = /(?:worker\.py|msryzen\.runtime\.worker)/i;

const defaultExecFile: BackendExecFileFn = (file, args, options) =>
  new Promise((resolve, reject) => {
    nodeExecFile(
      file,
      args,
      {
        cwd: options?.cwd,
        env: options?.env,
        timeout: options?.timeout ?? 15_000,
        maxBuffer: options?.maxBuffer ?? PS_MAX_BUFFER_BYTES,
        windowsHide: options?.windowsHide ?? true,
        encoding: "utf8",
      },
      (err, stdout, stderr) => {
        if (err) {
          reject(err);
          return;
        }
        resolve({ stdout: String(stdout), stderr: String(stderr) });
      },
    );
  });

const delay = (ms: number): Promise<void> =>
  new Promise((resolve) => {
    setTimeout(resolve, ms);
  });

const isRecord = (value: unknown): value is Record<string, unknown> =>
  typeof value === "object" && value !== null;

export const decideCloseAction = (
  activeRuns: ActiveBackgroundRun[],
  choice?: CloseDialogChoice,
): CloseDecision => {
  if (activeRuns.length === 0) {
    return { action: "quit", preserveDetachedWorkers: false, cancelRuns: false };
  }
  if (!choice) {
    return { action: "prompt" };
  }
  if (choice === "keep-background") {
    return { action: "quit", preserveDetachedWorkers: true, cancelRuns: false };
  }
  if (choice === "cancel-all") {
    return { action: "quit", preserveDetachedWorkers: false, cancelRuns: true };
  }
  return { action: "stay" };
};

export interface WinProcessRow {
  ProcessId: number;
  ParentProcessId: number;
  CommandLine: string;
}

// Walk the backend process tree while pruning detached worker.py subtrees so background jobs survive UI exit.
export const selectServerPidsExcludingWorkers = (
  rootPid: number,
  rows: WinProcessRow[],
): number[] => {
  const byParent = new Map<number, WinProcessRow[]>();
  for (const row of rows) {
    const list = byParent.get(row.ParentProcessId) ?? [];
    list.push(row);
    byParent.set(row.ParentProcessId, list);
  }
  const serverPids: number[] = [];
  const queue: number[] = [rootPid];
  const visited = new Set<number>([rootPid]);

  while (queue.length > 0) {
    const current = queue.shift();
    if (current === undefined) {
      continue;
    }
    serverPids.push(current);
    const children = byParent.get(current) ?? [];
    for (const child of children) {
      if (visited.has(child.ProcessId)) {
        continue;
      }
      if (WORKER_PATTERN.test(child.CommandLine)) {
        continue;
      }
      visited.add(child.ProcessId);
      queue.push(child.ProcessId);
    }
  }
  // Terminate children before parent so langgraph cannot respawn core-server during shutdown.
  return serverPids.reverse();
};

const parseWinProcessRows = (rawStdout: string): WinProcessRow[] => {
  const trimmed = rawStdout.trim();
  if (!trimmed) {
    return [];
  }
  const parsed: unknown = JSON.parse(trimmed);
  const items = Array.isArray(parsed) ? parsed : [parsed];
  const rows: WinProcessRow[] = [];
  for (const item of items) {
    if (!isRecord(item)) {
      continue;
    }
    const pid = Number(item.ProcessId);
    const ppid = Number(item.ParentProcessId);
    const cmd = typeof item.CommandLine === "string" ? item.CommandLine : "";
    if (Number.isInteger(pid) && pid > 0 && Number.isInteger(ppid) && ppid >= 0) {
      rows.push({ ProcessId: pid, ParentProcessId: ppid, CommandLine: cmd });
    }
  }
  return rows;
};

export class BackendSupervisor {
  private readonly paths: DesktopPaths;
  private readonly port: number;
  private readonly gitBashPath: string | null;
  private readonly onStatus?: (message: string) => void;
  private readonly platform: NodeJS.Platform;
  private readonly baseEnv: NodeJS.ProcessEnv;
  private readonly readyTimeoutMs: number;
  private readonly pollIntervalMs: number;
  private readonly fetchImpl: typeof fetch;
  private readonly spawnImpl: typeof nodeSpawn;
  private readonly execFileImpl: BackendExecFileFn;

  private child: ChildProcess | null = null;
  private logStream: fs.WriteStream | null = null;
  private exitInfo: { code: number | null; signal: NodeJS.Signals | null } | null = null;
  private spawnError: Error | null = null;
  private stopped = false;

  constructor(options: BackendSupervisorOptions) {
    this.paths = options.paths;
    this.port = options.port;
    this.gitBashPath = options.gitBashPath;
    this.onStatus = options.onStatus;
    this.platform = options.platform ?? process.platform;
    this.baseEnv = options.env ?? process.env;
    this.readyTimeoutMs = options.readyTimeoutMs ?? DEFAULT_READY_TIMEOUT_MS;
    this.pollIntervalMs = options.pollIntervalMs ?? DEFAULT_POLL_INTERVAL_MS;
    this.fetchImpl = options.fetchImpl ?? globalThis.fetch;
    this.spawnImpl = options.spawnImpl ?? nodeSpawn;
    this.execFileImpl = options.execFileImpl ?? defaultExecFile;
  }

  get baseUrl(): string {
    return `http://127.0.0.1:${this.port}`;
  }

  get appUrl(): string {
    return `${this.baseUrl}/?assistantId=deepagent`;
  }

  get isRunning(): boolean {
    return this.child !== null && this.exitInfo === null && this.spawnError === null;
  }

  buildBackendEnv(): NodeJS.ProcessEnv {
    const p = this.platform === "win32" ? path.win32 : path.posix;
    const delimiter = this.platform === "win32" ? ";" : ":";
    const agentDir = p.join(this.paths.appRoot, "agent");
    const existingPyPath = this.baseEnv.PYTHONPATH?.trim();
    const pythonPath = existingPyPath ? `${agentDir}${delimiter}${existingPyPath}` : agentDir;

    // Preserve all host proxy/network variables verbatim instead of stripping customer proxy settings.
    const env: NodeJS.ProcessEnv = {
      ...this.baseEnv,
      MSRYZEN_DATA_DIR: this.paths.dataDir,
      MSRYZEN_UI_DIST_DIR: this.paths.uiDistDir,
      MSRYZEN_API_URL: this.baseUrl,
      MSRYZEN_HOST: "127.0.0.1",
      MSRYZEN_PORT: String(this.port),
      LANGGRAPH_NO_VERSION_CHECK: "1",
      LOG_COLOR: "false",
      // Redirect bytecode cache into user dataDir so installDir stays read-only while cold startups stay fast.
      PYTHONPYCACHEPREFIX: p.join(this.paths.dataDir, "pycache"),
      PYTHONUTF8: "1",
      PYTHONIOENCODING: "utf-8",
      PYTHONPATH: pythonPath,
    };
    if (this.gitBashPath) {
      env.MSRYZEN_BASH = this.gitBashPath;
    }
    return env;
  }

  async generateThinConfig(): Promise<string> {
    ensureDataDirs(this.paths);
    // Use host-native path operations for fs I/O, then normalize to POSIX '/' for langgraph_api.
    const agentDir = path.resolve(this.paths.appRoot, "agent");
    const agentEntry = path.join(agentDir, "agent.py");
    const webappEntry = path.join(agentDir, "webapp.py");
    if (!fs.existsSync(agentEntry)) {
      throw new Error(`Agent entrypoint not found: ${agentEntry}`);
    }
    if (!fs.existsSync(webappEntry)) {
      throw new Error(`Webapp entrypoint not found: ${webappEntry}`);
    }
    const toPosix = (raw: string): string => raw.replace(/\\/g, "/");
    const rawOrigins = this.baseEnv.MSRYZEN_CORS_ORIGINS?.trim();
    const allowOrigins = rawOrigins
      ? rawOrigins
          .split(",")
          .map((item) => item.trim())
          .filter(Boolean)
      : [`http://127.0.0.1:${this.port}`, `http://localhost:${this.port}`];
    const payload = {
      dependencies: [toPosix(agentDir)],
      graphs: { deepagent: `${toPosix(agentEntry)}:make_agent` },
      http: {
        app: `${toPosix(webappEntry)}:app`,
        cors: {
          allow_origins: allowOrigins,
          allow_methods: ["*"],
          allow_headers: ["*"],
          allow_credentials: true,
          expose_headers: DEFAULT_EXPOSE_HEADERS,
        },
      },
      python_version: "3.12",
    };
    const dest = path.join(this.paths.dataDir, "langgraph.json");
    const tmp = `${dest}.${process.pid}.${Date.now()}.tmp`;
    fs.writeFileSync(tmp, `${JSON.stringify(payload, null, 2)}\n`, "utf8");
    fs.renameSync(tmp, dest);
    return dest;
  }

  async start(): Promise<void> {
    this.stopped = false;
    ensureDataDirs(this.paths);
    this.exitInfo = null;
    this.spawnError = null;

    const thinConfig = await this.generateThinConfig();
    if (this.stopped) {
      return;
    }

    this.logStream = fs.createWriteStream(this.paths.backendLogFile, { flags: "a" });
    this.logStream.write(
      `\n=== MSRyzen backend start (${new Date().toISOString()}) port=${this.port} ===\n`,
    );

    this.onStatus?.("正在启动 MSRyzen… / Starting MSRyzen...");
    const args = [
      "-X",
      "utf8",
      "-m",
      "langgraph_cli",
      "dev",
      "--config",
      thinConfig,
      "--host",
      "127.0.0.1",
      "--port",
      String(this.port),
      "--no-reload",
      "--n-jobs-per-worker",
      "4",
      "--no-browser",
      "--allow-blocking",
    ];
    const child = this.spawnImpl(this.paths.pythonExe, args, {
      cwd: this.paths.dataDir,
      env: this.buildBackendEnv(),
      stdio: ["ignore", "pipe", "pipe"],
      windowsHide: true,
    });
    this.child = child;
    child.stdout?.pipe(this.logStream, { end: false });
    child.stderr?.pipe(this.logStream, { end: false });
    child.once("error", (err) => {
      this.spawnError = err;
    });
    child.once("exit", (code, signal) => {
      this.exitInfo = { code, signal };
    });

    try {
      await this.waitForReady();
    } catch (err) {
      await this.stop({ preserveDetachedWorkers: true });
      throw err;
    }
    this.onStatus?.("分析服务已就绪 / Analysis server ready");
  }

  async waitForReady(): Promise<void> {
    const deadline = Date.now() + this.readyTimeoutMs;

    while (Date.now() < deadline) {
      if (this.spawnError) {
        throw new Error(`Failed to spawn backend process: ${this.spawnError.message}`);
      }
      if (this.exitInfo) {
        throw new Error(
          `Backend process exited early (code=${this.exitInfo.code}, signal=${this.exitInfo.signal}).`,
        );
      }
      if (await this.checkHealthOk()) {
        return;
      }
      await delay(this.pollIntervalMs);
    }
    throw new Error(
      `Backend server did not become ready within ${Math.round(this.readyTimeoutMs / 1000)}s.`,
    );
  }

  async checkHealthOk(): Promise<boolean> {
    try {
      const response = await this.fetchImpl(`${this.baseUrl}/ok`, {
        method: "GET",
        signal: AbortSignal.timeout(HTTP_TIMEOUT_MS),
      });
      if (!response.ok) {
        return false;
      }
      const body: unknown = await response.json();
      return isRecord(body) && body.ok === true;
    } catch {
      return false;
    }
  }

  async listWorkspaces(): Promise<{ id: string; name: string; path: string }[]> {
    const result = await this.fetchWorkspacesChecked();
    return result.workspaces;
  }

  private async fetchWorkspacesChecked(): Promise<{
    workspaces: { id: string; name: string; path: string }[];
    ok: boolean;
  }> {
    try {
      const response = await this.fetchImpl(`${this.baseUrl}/workspaces`, {
        method: "GET",
        signal: AbortSignal.timeout(HTTP_TIMEOUT_MS),
      });
      if (!response.ok) {
        return { workspaces: [], ok: false };
      }
      const body: unknown = await response.json();
      if (!Array.isArray(body)) {
        return { workspaces: [], ok: false };
      }
      const workspaces: { id: string; name: string; path: string }[] = [];
      for (const item of body) {
        if (isRecord(item) && typeof item.id === "string" && typeof item.path === "string") {
          const name = typeof item.name === "string" ? item.name : item.id;
          workspaces.push({ id: item.id, name, path: item.path });
        }
      }
      return { workspaces, ok: true };
    } catch {
      return { workspaces: [], ok: false };
    }
  }

  async inspectActiveBackgroundRuns(): Promise<ActiveRunsInspection> {
    const { workspaces, ok } = await this.fetchWorkspacesChecked();
    let inspectionFailed = !ok;
    const active: ActiveBackgroundRun[] = [];
    const seen = new Set<string>();

    for (const workspace of workspaces) {
      const lineage = await this.fetchLineageNodesChecked(workspace.id);
      if (!lineage.ok) {
        inspectionFailed = true;
      }
      for (const node of lineage.nodes) {
        if (typeof node.status !== "string" || !ACTIVE_RUN_STATUSES.has(node.status)) {
          continue;
        }
        const rawId = typeof node.run_id === "string" ? node.run_id : node.id;
        if (typeof rawId !== "string" || !rawId) {
          continue;
        }
        const dedupeKey = `${workspace.id}:${rawId}`;
        if (seen.has(dedupeKey)) {
          continue;
        }
        seen.add(dedupeKey);
        active.push({
          runId: rawId,
          tool: typeof node.tool === "string" ? node.tool : "",
          workspaceId: workspace.id,
        });
      }
    }
    return { runs: active, inspectionFailed };
  }

  async listActiveBackgroundRuns(): Promise<ActiveBackgroundRun[]> {
    const { runs } = await this.inspectActiveBackgroundRuns();
    return runs;
  }

  async cancelActiveRuns(runs: ActiveBackgroundRun[]): Promise<CancelRunResult[]> {
    const results: CancelRunResult[] = [];
    for (const run of runs) {
      const url =
        `${this.baseUrl}/runs/${encodeURIComponent(run.runId)}/cancel` +
        `?workspace_id=${encodeURIComponent(run.workspaceId)}`;
      try {
        const response = await this.fetchImpl(url, {
          method: "POST",
          headers: { "content-type": "application/json" },
          body: JSON.stringify({ workspace_id: run.workspaceId }),
          signal: AbortSignal.timeout(CANCEL_TIMEOUT_MS),
        });
        results.push({ runId: run.runId, workspaceId: run.workspaceId, ok: response.ok });
      } catch {
        results.push({ runId: run.runId, workspaceId: run.workspaceId, ok: false });
      }
    }
    return results;
  }

  async stop(options: StopBackendOptions): Promise<void> {
    this.stopped = true;
    const child = this.child;
    if (!child || !child.pid || this.exitInfo !== null) {
      this.closeLogStream();
      this.child = null;
      return;
    }
    if (this.platform === "win32") {
      await this.stopWindowsProcess(child.pid, options.preserveDetachedWorkers);
    } else {
      await this.stopPosixProcess(child);
    }
    this.child = null;
    this.closeLogStream();
  }

  private async fetchLineageNodesChecked(
    workspaceId: string,
  ): Promise<{ nodes: Record<string, unknown>[]; ok: boolean }> {
    try {
      const url = `${this.baseUrl}/runs/lineage?workspace_id=${encodeURIComponent(workspaceId)}`;
      const response = await this.fetchImpl(url, {
        method: "GET",
        signal: AbortSignal.timeout(HTTP_TIMEOUT_MS),
      });
      if (!response.ok) {
        return { nodes: [], ok: false };
      }
      const body: unknown = await response.json();
      if (!isRecord(body) || !Array.isArray(body.nodes)) {
        return { nodes: [], ok: false };
      }
      return { nodes: body.nodes.filter(isRecord), ok: true };
    } catch {
      return { nodes: [], ok: false };
    }
  }

  private async stopWindowsProcess(rootPid: number, preserveDetachedWorkers: boolean): Promise<void> {
    if (!preserveDetachedWorkers) {
      await this.safeExecTaskkill(["/PID", String(rootPid), "/T", "/F"]);
      return;
    }
    const targetPids = await this.collectWindowsServerPids(rootPid);
    for (const pid of targetPids) {
      // Omit /T so detached worker.py processes are never terminated when keeping background runs.
      await this.safeExecTaskkill(["/PID", String(pid), "/F"]);
    }
  }

  private async collectWindowsServerPids(rootPid: number): Promise<number[]> {
    // Filter descendants of rootPid inside PowerShell so stdout stays tiny and never hits maxBuffer.
    const psCommand = [
      `$all = Get-CimInstance Win32_Process | Select-Object ProcessId,ParentProcessId,CommandLine;`,
      `$byP = @{}; foreach ($r in $all) { if (-not $byP[$r.ParentProcessId]) { $byP[$r.ParentProcessId] = @() }; $byP[$r.ParentProcessId] += $r };`,
      `$q = [System.Collections.Generic.Queue[int]]::new(); $q.Enqueue(${rootPid});`,
      `$seen = [System.Collections.Generic.HashSet[int]]::new(); [void]$seen.Add(${rootPid});`,
      `$out = @(); while ($q.Count -gt 0) { $cur = $q.Dequeue(); foreach ($r in $all) { if ($r.ProcessId -eq $cur) { $out += $r } };`,
      `foreach ($c in ($byP[$cur] | ForEach-Object { $_ })) { if ($c -and $seen.Add([int]$c.ProcessId)) { $q.Enqueue([int]$c.ProcessId) } } };`,
      `$out | ConvertTo-Json -Compress`,
    ].join(" ");
    try {
      const { stdout } = await this.execFileImpl(
        resolveWindowsPowerShell(this.baseEnv),
        ["-NoProfile", "-NonInteractive", "-Command", psCommand],
        { timeout: PS_TIMEOUT_MS, maxBuffer: PS_MAX_BUFFER_BYTES, windowsHide: true },
      );
      const rows = parseWinProcessRows(stdout);
      const selected = selectServerPidsExcludingWorkers(rootPid, rows);
      return selected.length > 0 ? selected : [rootPid];
    } catch {
      // Fall back to terminating only the root backend PID without /T so workers stay untouched.
      return [rootPid];
    }
  }

  private async safeExecTaskkill(args: string[]): Promise<void> {
    try {
      await this.execFileImpl("taskkill", args, { timeout: 5_000, windowsHide: true });
    } catch {
      // Process may have already exited between inspection and termination.
    }
  }

  private async stopPosixProcess(child: ChildProcess): Promise<void> {
    const waitForExit = new Promise<void>((resolve) => {
      if (this.exitInfo !== null) { resolve(); return; }
      child.once("exit", () => resolve());
    });
    try { child.kill("SIGTERM"); } catch { return; }
    const exited = await Promise.race([waitForExit.then(() => true), delay(STOP_WAIT_MS).then(() => false)]);
    if (!exited && this.exitInfo === null) {
      try { child.kill("SIGKILL"); } catch { /* Ignore already-exited process error. */ }
      await Promise.race([waitForExit, delay(1_000)]);
    }
  }

  private closeLogStream(): void {
    if (this.logStream) {
      this.logStream.end();
      this.logStream = null;
    }
  }
}
