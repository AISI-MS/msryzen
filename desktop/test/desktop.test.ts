import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import fs from "node:fs";
import http from "node:http";
import net from "node:net";
import os from "node:os";
import path from "node:path";
import test from "node:test";
import type { IpcMainInvokeEvent } from "electron";
import {
  BackendSupervisor,
  decideCloseAction,
  selectServerPidsExcludingWorkers,
  type ActiveBackgroundRun,
} from "../src/main/backend";
import { applyPayloadRoot, resolveAppPaths, resolveDataDir } from "../src/main/paths";
import {
  ensurePayloadExtracted,
  PAYLOAD_ARCHIVE_NAME,
  PAYLOAD_HASH_NAME,
  PAYLOAD_READY_MARKER,
} from "../src/main/payload-bootstrap";
import { findFreeLoopbackPort } from "../src/main/ports";
import {
  checkUpgradeWorkerLocks,
  detectGitBash,
} from "../src/main/preflight";
import {
  checkSender,
  isRuntimePage,
  lockNavigation,
  openExternalIfSafe,
  type AllowedPages,
} from "../src/main/security";

test("paths: resolveDataDir honors MSRYZEN_DATA_DIR override and OS defaults", () => {
  assert.equal(
    resolveDataDir({
      env: { MSRYZEN_DATA_DIR: "/custom/data" },
      platform: "linux",
      homeDir: "/home/alice",
    }),
    "/custom/data",
  );

  assert.equal(
    resolveDataDir({
      env: { APPDATA: "C:\\Users\\Alice\\AppData\\Roaming" },
      platform: "win32",
      homeDir: "C:\\Users\\Alice",
    }),
    "C:\\Users\\Alice\\AppData\\Roaming\\MSRyzen",
  );

  assert.equal(
    resolveDataDir({
      env: {},
      platform: "linux",
      homeDir: "/home/alice",
    }),
    "/home/alice/.local/share/msryzen",
  );
});

test("paths: resolveAppPaths resolves packaged Windows layout and dev Linux layout", () => {
  const existing = new Set<string>([
    "C:\\Program Files\\MSRyzen\\resources\\payload\\app\\ui-out\\index.html",
  ]);
  const packaged = resolveAppPaths({
    isPackaged: true,
    platform: "win32",
    resourcesPath: "C:\\Program Files\\MSRyzen\\resources",
    env: { APPDATA: "C:\\Users\\Bob\\AppData\\Roaming" },
    existsSync: (target) => existing.has(target),
  });

  assert.equal(packaged.dataDir, "C:\\Users\\Bob\\AppData\\Roaming\\MSRyzen");
  assert.equal(packaged.logsDir, "C:\\Users\\Bob\\AppData\\Roaming\\MSRyzen\\logs");
  assert.equal(packaged.appRoot, "C:\\Program Files\\MSRyzen\\resources\\payload\\app");
  assert.equal(
    packaged.pythonExe,
    "C:\\Program Files\\MSRyzen\\resources\\payload\\runtime\\python\\python.exe",
  );
  assert.equal(
    packaged.bundledGitBash,
    "C:\\Program Files\\MSRyzen\\resources\\payload\\runtime\\git\\usr\\bin\\bash.exe",
  );
  assert.equal(packaged.uiDistDir, "C:\\Program Files\\MSRyzen\\resources\\payload\\app\\ui-out");

  const devExisting = new Set<string>([
    "/repo/.venv/bin/python",
    "/repo/ui/out/index.html",
  ]);
  const dev = resolveAppPaths({
    isPackaged: false,
    platform: "linux",
    repoRoot: "/repo",
    env: { MSRYZEN_DATA_DIR: "/tmp/msryzen-dev" },
    existsSync: (target) => devExisting.has(target),
  });
  assert.equal(dev.appRoot, "/repo");
  assert.equal(dev.pythonExe, "/repo/.venv/bin/python");
  assert.equal(dev.uiDistDir, "/repo/ui/out");
});

test("ports: findFreeLoopbackPort skips occupied port on 127.0.0.1", async () => {
  const blocker = net.createServer();
  await new Promise<void>((resolve) => blocker.listen(0, "127.0.0.1", resolve));
  const address = blocker.address();
  assert.ok(address && typeof address === "object");
  const busyPort = address.port;

  try {
    const allocated = await findFreeLoopbackPort(busyPort, 10);
    assert.notEqual(allocated, busyPort);
    assert.ok(allocated > busyPort && allocated < busyPort + 10);
  } finally {
    await new Promise<void>((resolve) => blocker.close(() => resolve()));
  }

  await assert.rejects(() => findFreeLoopbackPort(0, 5), RangeError);
  await assert.rejects(() => findFreeLoopbackPort(18980, 0), RangeError);
});

test("preflight: detectGitBash prefers bundled bash then standard Windows locations", () => {
  const bundled = "C:\\MSRyzen\\resources\\payload\\runtime\\git\\usr\\bin\\bash.exe";
  const resBundled = detectGitBash(bundled, {
    platform: "win32",
    env: {},
    existsSync: (target) => target === bundled,
  });
  assert.deepEqual(resBundled, { found: true, path: bundled, bundled: true });

  const systemGit = "C:\\Program Files\\Git\\usr\\bin\\bash.exe";
  const resSystem = detectGitBash(bundled, {
    platform: "win32",
    env: { ProgramFiles: "C:\\Program Files" },
    existsSync: (target) => target === systemGit,
  });
  assert.deepEqual(resSystem, { found: true, path: systemGit, bundled: false });

  const resMissing = detectGitBash(bundled, {
    platform: "win32",
    env: {},
    existsSync: () => false,
  });
  assert.deepEqual(resMissing, { found: false, path: null, bundled: false });
});

test("preflight: checkUpgradeWorkerLocks isolates worker.py inside installDir", async () => {
  const mockJson = JSON.stringify([
    {
      ProcessId: 4010,
      ExecutablePath: "C:\\MSRyzen\\resources\\payload\\runtime\\python\\python.exe",
      CommandLine: "python.exe -m msryzen.runtime.worker --job /tmp/job.json",
    },
    {
      ProcessId: 4011,
      ExecutablePath: "C:\\MSRyzen\\resources\\payload\\runtime\\python\\python.exe",
      CommandLine: "python.exe -m langgraph_cli dev",
    },
    {
      ProcessId: 4012,
      ExecutablePath: "D:\\OtherPython\\python.exe",
      CommandLine: "python.exe worker.py",
    },
  ]);

  const result = await checkUpgradeWorkerLocks("C:\\MSRyzen", {
    platform: "win32",
    execFile: async () => ({ stdout: mockJson, stderr: "" }),
  });
  assert.equal(result.locked, true);
  assert.equal(result.processes.length, 1);
  assert.equal(result.processes[0]?.pid, 4010);

  const failOpen = await checkUpgradeWorkerLocks("C:\\MSRyzen", {
    platform: "win32",
    execFile: async () => {
      throw new Error("cim failed");
    },
  });
  assert.deepEqual(failOpen, { locked: false, processes: [] });
});

test("security: checkSender and openExternalIfSafe enforce origin boundaries", () => {
  const allowed: AllowedPages = {
    runtimeHttpOrigins: new Set(["http://127.0.0.1:18980"]),
    splashUrl: "file:///app/splash.html",
  };
  const makeEvent = (url: string, hasParent = false): IpcMainInvokeEvent =>
    ({
      senderFrame: { url, parent: hasParent ? {} : null },
    }) as unknown as IpcMainInvokeEvent;

  assert.doesNotThrow(() => checkSender(makeEvent("http://127.0.0.1:18980/?assistantId=deepagent"), "app", allowed));
  assert.doesNotThrow(() => checkSender(makeEvent("file:///app/splash.html"), "splash", allowed));
  assert.throws(() => checkSender(makeEvent("http://127.0.0.1:18980/"), "splash", allowed));
  assert.throws(() => checkSender(makeEvent("https://evil.example/"), "app", allowed));
  assert.throws(() => checkSender(makeEvent("http://127.0.0.1:18980/", true), "app", allowed));

  assert.equal(isRuntimePage("http://127.0.0.1:18980/files/html/ws/report.html", allowed), false);
  assert.equal(isRuntimePage("http://127.0.0.1:18980/%66iles/html/ws/report.html", allowed), false);
  assert.equal(isRuntimePage("http://127.0.0.1:18980/%E0%A4%A", allowed), false);

  const opened: string[] = [];
  assert.equal(openExternalIfSafe("https://git-scm.com/downloads/win", (u) => opened.push(u), allowed), true);
  assert.equal(openExternalIfSafe("http://127.0.0.1:18983/datasets/demo", (u) => opened.push(u), allowed), true);
  assert.equal(openExternalIfSafe("http://localhost:18983/datasets/demo", (u) => opened.push(u), allowed), true);
  assert.equal(openExternalIfSafe("http://[::1]:18983/datasets/demo", (u) => opened.push(u), allowed), true);
  assert.equal(openExternalIfSafe("http://example.com/", (u) => opened.push(u), allowed), false);
  assert.equal(openExternalIfSafe("http://user:pass@127.0.0.1:18983/", (u) => opened.push(u), allowed), false);
  assert.equal(openExternalIfSafe("https://user@example.com/", (u) => opened.push(u), allowed), false);
  assert.equal(openExternalIfSafe("http://127.0.0.1:0/", (u) => opened.push(u), allowed), false);
  assert.equal(openExternalIfSafe("http://127.0.0.1:18980/files/html/ws/report.html", (u) => opened.push(u), allowed), false);
  assert.equal(openExternalIfSafe("http://localhost:18980/files/html/ws/report.html", (u) => opened.push(u), allowed), false);
  assert.equal(openExternalIfSafe("http://[::1]:18980/files/html/ws/report.html", (u) => opened.push(u), allowed), false);
  assert.equal(openExternalIfSafe("http://127.0.0.1:18980/%66iles/html/ws/report.html", (u) => opened.push(u), allowed), false);
  assert.equal(openExternalIfSafe("file:///etc/passwd", (u) => opened.push(u), allowed), false);
  assert.deepEqual(opened, [
    "https://git-scm.com/downloads/win",
    "http://127.0.0.1:18983/datasets/demo",
    "http://localhost:18983/datasets/demo",
    "http://[::1]:18983/datasets/demo",
  ]);

  // Verify lockNavigation event chain (will-navigate, main/subframe will-redirect, window open, webview).
  const handlers = new Map<string, (...args: unknown[]) => void>();
  let openHandler: ((details: { url: string }) => { action: string }) | undefined;
  const fakeWc = {
    on: (ev: string, fn: (...args: unknown[]) => void) => handlers.set(ev, fn),
    setWindowOpenHandler: (fn: (details: { url: string }) => { action: string }) => {
      openHandler = fn;
    },
  } as unknown as Electron.WebContents;
  const navOpened: string[] = [];
  lockNavigation(fakeWc, allowed, (u) => navOpened.push(u));
  let prevented = false;
  handlers.get("will-navigate")?.({ preventDefault: () => { prevented = true; } }, "http://127.0.0.1:18980/%66iles/html/a.html");
  assert.equal(prevented, true);
  assert.deepEqual(navOpened, []);
  prevented = false;
  handlers.get("will-redirect")?.({ preventDefault: () => { prevented = true; } }, "http://127.0.0.1:18983/next", false, false);
  assert.equal(prevented, false);
  assert.deepEqual(navOpened, []);
  assert.deepEqual(openHandler?.({ url: "http://127.0.0.1:18983/datasets/x" }), { action: "deny" });
  assert.deepEqual(navOpened, ["http://127.0.0.1:18983/datasets/x"]);
  prevented = false;
  handlers.get("will-attach-webview")?.({ preventDefault: () => { prevented = true; } });
  assert.equal(prevented, true);
});

test("backend: buildBackendEnv preserves user proxies and injects required runtime env", () => {
  const paths = resolveAppPaths({
    isPackaged: true,
    platform: "win32",
    resourcesPath: "C:\\MSRyzen\\resources",
    env: { APPDATA: "C:\\Users\\Test\\AppData\\Roaming" },
    existsSync: () => false,
  });
  const supervisor = new BackendSupervisor({
    paths,
    port: 18985,
    gitBashPath: "C:\\Program Files\\Git\\usr\\bin\\bash.exe",
    platform: "win32",
    env: {
      HTTP_PROXY: "http://corp-proxy:8080",
      HTTPS_PROXY: "http://corp-proxy:8080",
      NO_PROXY: "localhost,127.0.0.1",
    },
  });

  const env = supervisor.buildBackendEnv();
  assert.equal(env.HTTP_PROXY, "http://corp-proxy:8080");
  assert.equal(env.HTTPS_PROXY, "http://corp-proxy:8080");
  assert.equal(env.NO_PROXY, "localhost,127.0.0.1");
  assert.equal(env.MSRYZEN_DATA_DIR, paths.dataDir);
  assert.equal(env.MSRYZEN_UI_DIST_DIR, paths.uiDistDir);
  assert.equal(env.MSRYZEN_API_URL, "http://127.0.0.1:18985");
  assert.equal(env.MSRYZEN_HOST, "127.0.0.1");
  assert.equal(env.MSRYZEN_PORT, "18985");
  assert.equal(env.LANGGRAPH_NO_VERSION_CHECK, "1");
  assert.equal(env.PYTHONUTF8, "1");
  assert.equal(env.PYTHONIOENCODING, "utf-8");
  assert.equal(env.MSRYZEN_BASH, "C:\\Program Files\\Git\\usr\\bin\\bash.exe");
});

test("backend: HTTP /ok polling, active run discovery, and run cancellation against fake server", async () => {
  let okCalls = 0;
  const cancelled: { runId: string; workspaceId: string | null }[] = [];

  const server = http.createServer((req, res) => {
    const reqUrl = new URL(req.url ?? "/", "http://127.0.0.1");
    if (req.method === "GET" && reqUrl.pathname === "/ok") {
      okCalls += 1;
      res.writeHead(okCalls >= 2 ? 200 : 503, { "content-type": "application/json" });
      res.end(JSON.stringify(okCalls >= 2 ? { ok: true } : { ok: false }));
      return;
    }
    if (req.method === "GET" && reqUrl.pathname === "/workspaces") {
      res.writeHead(200, { "content-type": "application/json" });
      res.end(
        JSON.stringify([
          { id: "ws-1", name: "Proj 1", path: "/data/proj1" },
          { id: "ws-2", name: "Proj 2", path: "/data/proj2" },
        ]),
      );
      return;
    }
    if (req.method === "GET" && reqUrl.pathname === "/runs/lineage") {
      const wsId = reqUrl.searchParams.get("workspace_id");
      const nodes =
        wsId === "ws-1"
          ? [
              { run_id: "run-active-1", tool: "diann", status: "running" },
              { run_id: "run-done-1", tool: "topfd", status: "completed" },
            ]
          : [{ run_id: "run-active-2", tool: "sage", status: "running" }];
      res.writeHead(200, { "content-type": "application/json" });
      res.end(JSON.stringify({ nodes, edges: [] }));
      return;
    }
    if (req.method === "POST" && reqUrl.pathname.endsWith("/cancel")) {
      const runId = reqUrl.pathname.split("/")[2] ?? "";
      cancelled.push({ runId, workspaceId: reqUrl.searchParams.get("workspace_id") });
      res.writeHead(200, { "content-type": "application/json" });
      res.end(JSON.stringify({ status: "cancelled" }));
      return;
    }
    res.writeHead(404);
    res.end();
  });

  await new Promise<void>((resolve) => server.listen(0, "127.0.0.1", resolve));
  const address = server.address();
  assert.ok(address && typeof address === "object");

  const tempDir = fs.mkdtempSync(path.join(os.tmpdir(), "msryzen-desktop-test-"));
  try {
    const paths = resolveAppPaths({
      isPackaged: false,
      repoRoot: tempDir,
      env: { MSRYZEN_DATA_DIR: path.join(tempDir, "data") },
    });
    const supervisor = new BackendSupervisor({
      paths,
      port: address.port,
      gitBashPath: null,
      readyTimeoutMs: 5_000,
      pollIntervalMs: 25,
    });

    await supervisor.waitForReady();
    assert.ok(okCalls >= 2);

    const active = await supervisor.listActiveBackgroundRuns();
    assert.deepEqual(active, [
      { runId: "run-active-1", tool: "diann", workspaceId: "ws-1" },
      { runId: "run-active-2", tool: "sage", workspaceId: "ws-2" },
    ]);

    const results = await supervisor.cancelActiveRuns(active);
    assert.deepEqual(results, [
      { runId: "run-active-1", workspaceId: "ws-1", ok: true },
      { runId: "run-active-2", workspaceId: "ws-2", ok: true },
    ]);
    assert.deepEqual(cancelled, [
      { runId: "run-active-1", workspaceId: "ws-1" },
      { runId: "run-active-2", workspaceId: "ws-2" },
    ]);
  } finally {
    await new Promise<void>((resolve) => server.close(() => resolve()));
    fs.rmSync(tempDir, { recursive: true, force: true });
  }
});

test("backend: Windows stop preserves detached worker.py when requested and kills tree otherwise", async () => {
  const rows = [
    { ProcessId: 100, ParentProcessId: 1, CommandLine: "python.exe -m langgraph_cli dev" },
    { ProcessId: 101, ParentProcessId: 100, CommandLine: "python.exe core-server" },
    { ProcessId: 200, ParentProcessId: 101, CommandLine: "python.exe -m msryzen.runtime.worker --job j1" },
    { ProcessId: 201, ParentProcessId: 200, CommandLine: "diann.exe --threads 4" },
  ];
  assert.deepEqual(selectServerPidsExcludingWorkers(100, rows), [101, 100]);

  const tempDir = fs.mkdtempSync(path.join(os.tmpdir(), "msryzen-stop-test-"));
  const server = http.createServer((_req, res) => {
    res.writeHead(200, { "content-type": "application/json" });
    res.end(JSON.stringify({ ok: true }));
  });
  await new Promise<void>((resolve) => server.listen(0, "127.0.0.1", resolve));
  const addr = server.address();
  assert.ok(addr && typeof addr === "object");

  try {
    fs.mkdirSync(path.join(tempDir, "agent"), { recursive: true });
    fs.writeFileSync(path.join(tempDir, "agent", "agent.py"), "make_agent = None\n");
    fs.writeFileSync(path.join(tempDir, "agent", "webapp.py"), "app = None\n");
    const paths = resolveAppPaths({
      isPackaged: false,
      repoRoot: tempDir,
      env: { MSRYZEN_DATA_DIR: path.join(tempDir, "data") },
    });

    const recordedCalls: { file: string; args: string[] }[] = [];
    const runMockStop = async (preserveDetachedWorkers: boolean) => {
      recordedCalls.length = 0;
      const fakeChild = spawn(process.execPath, ["-e", "setInterval(() => {}, 1000)"], {
        stdio: ["ignore", "pipe", "pipe"],
      });
      const fakePid = fakeChild.pid ?? 100;
      const winRows = [
        { ProcessId: fakePid, ParentProcessId: 1, CommandLine: "python.exe -m langgraph_cli dev" },
        { ProcessId: fakePid + 1, ParentProcessId: fakePid, CommandLine: "python.exe core-server" },
        { ProcessId: fakePid + 2, ParentProcessId: fakePid + 1, CommandLine: "python.exe worker.py" },
      ];
      try {
        const sup = new BackendSupervisor({
          paths,
          port: addr.port,
          gitBashPath: null,
          platform: "win32",
          readyTimeoutMs: 2_000,
          pollIntervalMs: 10,
          spawnImpl: (() => fakeChild) as unknown as typeof spawn,
          execFileImpl: async (file, args) => {
            recordedCalls.push({ file, args });
            if (/powershell\.exe$/i.test(file)) {
              return { stdout: JSON.stringify(winRows), stderr: "" };
            }
            return { stdout: "", stderr: "" };
          },
        });
        await sup.start();
        await sup.stop({ preserveDetachedWorkers });
        return fakePid;
      } finally {
        fakeChild.kill("SIGKILL");
      }
    };

    const pidPreserve = await runMockStop(true);
    const taskkillsPreserve = recordedCalls.filter((c) => c.file === "taskkill");
    assert.deepEqual(
      taskkillsPreserve.map((c) => c.args),
      [
        ["/PID", String(pidPreserve + 1), "/F"],
        ["/PID", String(pidPreserve), "/F"],
      ],
    );
    assert.ok(taskkillsPreserve.every((c) => !c.args.includes("/T")));

    const pidFull = await runMockStop(false);
    const taskkillsFull = recordedCalls.filter((c) => c.file === "taskkill");
    assert.deepEqual(
      taskkillsFull.map((c) => c.args),
      [["/PID", String(pidFull), "/T", "/F"]],
    );
  } finally {
    await new Promise<void>((resolve) => server.close(() => resolve()));
    fs.rmSync(tempDir, { recursive: true, force: true });
  }
});

test("backend: decideCloseAction handles empty runs and all three dialog choices", () => {
  const sampleRuns: ActiveBackgroundRun[] = [
    { runId: "r1", tool: "diann", workspaceId: "ws-1" },
  ];
  assert.deepEqual(decideCloseAction([]), {
    action: "quit",
    preserveDetachedWorkers: false,
    cancelRuns: false,
  });
  assert.deepEqual(decideCloseAction(sampleRuns), { action: "prompt" });
  assert.deepEqual(decideCloseAction(sampleRuns, "keep-background"), {
    action: "quit",
    preserveDetachedWorkers: true,
    cancelRuns: false,
  });
  assert.deepEqual(decideCloseAction(sampleRuns, "cancel-all"), {
    action: "quit",
    preserveDetachedWorkers: false,
    cancelRuns: true,
  });
  assert.deepEqual(decideCloseAction(sampleRuns, "stay-open"), { action: "stay" });
});

test("security: isRuntimePage excludes /files/html and validateRevealTarget blocks UNC/traversal/escape", async () => {
  const { isRuntimePage, validateRevealTarget } = await import("../src/main/security");
  const allowed = {
    runtimeHttpOrigins: new Set(["http://127.0.0.1:18980"]),
    splashUrl: "file:///splash.html",
  };
  assert.equal(isRuntimePage("http://127.0.0.1:18980/?assistantId=deepagent", allowed), true);
  assert.equal(isRuntimePage("http://127.0.0.1:18980/files/html/ws1/report.html", allowed), false);
  assert.equal(isRuntimePage("http://127.0.0.1:18980/files", allowed), false);

  const rootsWin = ["C:\\Users\\Alice\\ws", "C:\\Users\\Alice\\AppData\\Roaming\\MSRyzen"];
  const identity = (p: string) => p;
  assert.equal(
    validateRevealTarget("C:\\Users\\Alice\\ws\\runs\\r1\\out.tsv", rootsWin, {
      platform: "win32",
      realpathSync: identity,
    }),
    "C:\\Users\\Alice\\ws\\runs\\r1\\out.tsv",
  );
  for (const bad of [
    "\\\\attacker\\share\\leak",
    "//attacker/share/leak",
    "\\\\?\\C:\\Windows\\System32",
    "C:\\Users\\Alice\\ws\\..\\..\\Windows\\System32\\cmd.exe",
    "file:///C:/Users/Alice/ws",
    "C:\\Users\\Alice\\ws\u0000evil",
  ]) {
    assert.throws(() =>
      validateRevealTarget(bad, rootsWin, { platform: "win32", realpathSync: identity }),
    );
  }
});

test("backend: buildBackendEnv redirects pycache, generateThinConfig writes POSIX langgraph.json without spawning python", async () => {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), "msryzen-cfg-"));
  try {
    fs.mkdirSync(path.join(root, "agent"), { recursive: true });
    fs.writeFileSync(path.join(root, "agent", "agent.py"), "make_agent = None\n");
    fs.writeFileSync(path.join(root, "agent", "webapp.py"), "app = None\n");
    const dataDir = path.join(root, "data");
    const paths = resolveAppPaths({
      isPackaged: false,
      repoRoot: root,
      platform: process.platform,
      env: { MSRYZEN_DATA_DIR: dataDir },
    });
    const okSup = new BackendSupervisor({
      paths,
      port: 18999,
      gitBashPath: null,
      platform: process.platform,
      execFileImpl: async () => {
        throw new Error("generateThinConfig must not spawn python");
      },
      fetchImpl: (async (url: string | URL | Request) => {
        const s = String(url);
        if (s.endsWith("/workspaces")) {
          return new Response(JSON.stringify([{ id: "w1", name: "w1", path: "/ws" }]), { status: 200 });
        }
        return new Response(
          JSON.stringify({ nodes: [{ run_id: "r-pend", tool: "topfd", status: "pending" }] }),
          { status: 200 },
        );
      }) as typeof fetch,
    });
    const env = okSup.buildBackendEnv();
    assert.equal(env.LOG_COLOR, "false");
    assert.equal(env.PYTHONDONTWRITEBYTECODE, undefined);
    assert.equal(env.PYTHONPYCACHEPREFIX, path.join(dataDir, "pycache"));

    const cfgPath = await okSup.generateThinConfig();
    const parsed = JSON.parse(fs.readFileSync(cfgPath, "utf8")) as {
      graphs: { deepagent: string };
      http: { app: string; cors: { allow_origins: string[] } };
    };
    assert.ok(parsed.graphs.deepagent.endsWith("/agent/agent.py:make_agent"));
    assert.ok(parsed.http.app.endsWith("/agent/webapp.py:app"));
    assert.deepEqual(parsed.http.cors.allow_origins, ["http://127.0.0.1:18999", "http://localhost:18999"]);

    const inspected = await okSup.inspectActiveBackgroundRuns();
    assert.equal(inspected.inspectionFailed, false);
    assert.equal(inspected.runs.length, 1);
    assert.equal(inspected.runs[0]?.runId, "r-pend");

    const failSup = new BackendSupervisor({
      paths,
      port: 18999,
      gitBashPath: null,
      platform: "linux",
      fetchImpl: (async () => {
        throw new Error("connection refused");
      }) as unknown as typeof fetch,
    });
    const failed = await failSup.inspectActiveBackgroundRuns();
    assert.equal(failed.inspectionFailed, true);
    assert.deepEqual(failed.runs, []);
  } finally {
    fs.rmSync(root, { recursive: true, force: true });
  }
});

test("payload-bootstrap: extracts in-place, validates sha256 fail-closed, skips when ready, and supports applyPayloadRoot", async () => {
  const crypto = await import("node:crypto");
  const root = fs.mkdtempSync(path.join(os.tmpdir(), "msryzen-bootstrap-"));
  try {
    const resourcesPath = path.join(root, "resources");
    const payloadDir = path.join(resourcesPath, "payload");
    const dataDir = path.join(root, "data");
    fs.mkdirSync(payloadDir, { recursive: true });

    // No archive present -> instant no-op.
    const noop = await ensurePayloadExtracted({ resourcesPath, dataDir, platform: "win32" });
    assert.equal(noop.extracted, false);
    assert.equal(noop.payloadDir, payloadDir);

    // Write dummy archive + mismatched sha256 -> fail-closed.
    const archivePath = path.join(payloadDir, PAYLOAD_ARCHIVE_NAME);
    const hashPath = path.join(payloadDir, PAYLOAD_HASH_NAME);
    const payloadBytes = Buffer.from("fake-zip-bytes");
    fs.writeFileSync(archivePath, payloadBytes);
    fs.writeFileSync(hashPath, "0".repeat(64) + "\n", "utf8");
    await assert.rejects(
      () => ensurePayloadExtracted({ resourcesPath, dataDir, platform: "win32" }),
      /integrity mismatch/i,
    );

    // Valid sha256 -> fake extractor writes required files -> commits ready marker and removes archive.
    const validHash = crypto.createHash("sha256").update(payloadBytes).digest("hex");
    fs.writeFileSync(hashPath, `${validHash}\n`, "utf8");
    let extractCalls = 0;
    const res = await ensurePayloadExtracted({
      resourcesPath,
      dataDir,
      platform: "win32",
      execFile: async (_file, args, opts) => {
        extractCalls += 1;
        const dst = opts.env?.MSRYZEN_ZIP_DST ?? args[args.length - 1] ?? "";
        fs.mkdirSync(path.join(dst, "app", "ui-out"), { recursive: true });
        fs.writeFileSync(path.join(dst, "app", "ui-out", "index.html"), "<html/>");
        fs.mkdirSync(path.join(dst, "runtime", "python"), { recursive: true });
        fs.writeFileSync(path.join(dst, "runtime", "python", "python.exe"), "py");
        return { stdout: "", stderr: "" };
      },
    });
    assert.equal(res.extracted, true);
    assert.equal(res.inPlace, true);
    assert.equal(extractCalls, 1);
    assert.equal(fs.existsSync(archivePath), false);
    assert.equal(fs.existsSync(hashPath), false);
    assert.equal(fs.readFileSync(path.join(payloadDir, PAYLOAD_READY_MARKER), "utf8").trim(), validHash);

    const updated = applyPayloadRoot(
      resolveAppPaths({ isPackaged: true, platform: "win32", resourcesPath, env: { APPDATA: dataDir } }),
      "C:\\Users\\Alice\\AppData\\Local\\MSRyzen\\payload\\abcdef123456",
      { platform: "win32", env: {} },
    );
    assert.equal(
      updated.pythonExe,
      "C:\\Users\\Alice\\AppData\\Local\\MSRyzen\\payload\\abcdef123456\\runtime\\python\\python.exe",
    );
    assert.equal(
      updated.uiDistDir,
      "C:\\Users\\Alice\\AppData\\Local\\MSRyzen\\payload\\abcdef123456\\app\\ui-out",
    );
  } finally {
    fs.rmSync(root, { recursive: true, force: true });
  }
});
