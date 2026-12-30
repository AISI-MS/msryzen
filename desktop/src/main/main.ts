import fs from "node:fs";
import path from "node:path";
import { pathToFileURL } from "node:url";
import {
  app,
  BrowserWindow,
  dialog,
  ipcMain,
  Menu,
  nativeImage,
  screen,
  shell,
  Tray,
  type IpcMainInvokeEvent,
} from "electron";
import {
  BackendSupervisor,
  decideCloseAction,
  type ActiveBackgroundRun,
  type CloseDialogChoice,
} from "./backend";
import { applyPayloadRoot, ensureDataDirs, resolveAppPaths, type DesktopPaths } from "./paths";
import { ensurePayloadExtracted } from "./payload-bootstrap";
import { findFreeLoopbackPort } from "./ports";
import {
  checkUpgradeWorkerLocks,
  detectGitBash,
  GIT_FOR_WINDOWS_URL,
  type GitBashResult,
  type UpgradeLockResult,
} from "./preflight";
import {
  checkSender,
  lockNavigation,
  openExternalIfSafe,
  validateRevealTarget,
  type AllowedPages,
  type IpcScope,
} from "./security";
import {
  DEFAULT_WINDOW_SIZE,
  loadWindowState,
  MIN_WINDOW_SIZE,
  resolveWindowState,
  saveWindowState,
} from "./window-state";

export interface SplashNotice {
  code: string;
  title: string;
  detail: string;
}

export interface SplashStatus {
  phase: "starting" | "ready" | "failed";
  message: string;
  port: number | null;
  dataDir: string;
  logFile: string;
  error: string | null;
  notices: SplashNotice[];
}

const APP_NAME = "MSRyzen";
const BUILD_DIR = path.resolve(__dirname, "..", "..", "..", "build");
const APP_ICON = path.join(BUILD_DIR, process.platform === "win32" ? "icon.ico" : "icon.png");
const TRAY_ICON = APP_ICON;
const SPLASH_FILE = path.resolve(__dirname, "..", "renderer", "splash.html");
const SPLASH_URL = pathToFileURL(SPLASH_FILE).href;

let paths: DesktopPaths = resolveAppPaths({
  isPackaged: app.isPackaged,
  resourcesPath: process.resourcesPath,
});

const logShell = (message: string): void => {
  try {
    fs.appendFileSync(paths.shellLogFile, `[${new Date().toISOString()}] ${message}\n`);
  } catch {
    // Logging must never crash the desktop shell.
  }
};

const allowedPages: AllowedPages = {
  runtimeHttpOrigins: new Set<string>(),
  splashUrl: SPLASH_URL,
};

let mainWindow: BrowserWindow | null = null;
let tray: Tray | null = null;
let supervisor: BackendSupervisor | null = null;
let startupRunning = false;
let quitInProgress = false;
let allowImmediateQuit = false;
let windowStateTimer: NodeJS.Timeout | undefined;

let splashStatus: SplashStatus = {
  phase: "starting",
  message: "正在初始化运行环境… / Initializing runtime...",
  port: null,
  dataDir: paths.dataDir,
  logFile: paths.backendLogFile,
  error: null,
  notices: [],
};

const windowStateFile = (): string => path.join(paths.dataDir, "window-state.json");

const publishStatus = (patch: Partial<SplashStatus>): void => {
  splashStatus = { ...splashStatus, ...patch };
  if (mainWindow && !mainWindow.isDestroyed()) {
    mainWindow.webContents.send("desktop:splash-status", splashStatus);
  }
};

const showMainWindow = (): void => {
  if (!mainWindow || mainWindow.isDestroyed()) {
    return;
  }
  if (mainWindow.isMinimized()) {
    mainWindow.restore();
  }
  mainWindow.show();
  mainWindow.focus();
};

const openLogsLocation = async (): Promise<void> => {
  if (fs.existsSync(paths.backendLogFile)) {
    shell.showItemInFolder(paths.backendLogFile);
    return;
  }
  await shell.openPath(paths.logsDir);
};

const revealActiveWorkspaceRuns = async (): Promise<void> => {
  const workspaces = supervisor ? await supervisor.listWorkspaces() : [];
  const targetWorkspace = workspaces[0];
  if (targetWorkspace) {
    const runsDir = path.join(targetWorkspace.path, "runs");
    if (fs.existsSync(runsDir)) {
      shell.showItemInFolder(runsDir);
      return;
    }
    if (fs.existsSync(targetWorkspace.path)) {
      shell.showItemInFolder(targetWorkspace.path);
      return;
    }
  }
  await shell.openPath(paths.dataDir);
};

const promptActiveRunsDialog = async (
  runs: ActiveBackgroundRun[],
): Promise<CloseDialogChoice> => {
  const previewList = runs
    .slice(0, 6)
    .map((r) => `• ${r.tool || "task"} (${r.runId})`)
    .join("\n");
  const extra = runs.length > 6 ? `\n… 共 ${runs.length} 个后台任务` : "";
  const buttons = ["保持后台计算继续运行并退出界面", "取消全部任务并退出", "取消"];
  const options: Electron.MessageBoxOptions = {
    type: "question",
    title: APP_NAME,
    message: `当前有 ${runs.length} 个后台质谱计算任务正在运行`,
    detail: `${previewList}${extra}\n\n选择「保持后台计算继续运行并退出界面」后，独立 worker.py 将继续运行，下次打开会自动对账与恢复。`,
    buttons,
    defaultId: 0,
    cancelId: 2,
  };
  const result = mainWindow
    ? await dialog.showMessageBox(mainWindow, options)
    : await dialog.showMessageBox(options);
  if (result.response === 0) {
    return "keep-background";
  }
  if (result.response === 1) {
    return "cancel-all";
  }
  return "stay-open";
};

const performGuardedQuit = async (): Promise<void> => {
  if (allowImmediateQuit || quitInProgress) {
    return;
  }
  quitInProgress = true;
  try {
    const inspected = supervisor
      ? await supervisor.inspectActiveBackgroundRuns()
      : { runs: [], inspectionFailed: false };
    const activeRuns = inspected.runs;
    let decision = decideCloseAction(activeRuns);
    if (decision.action === "prompt") {
      const choice = await promptActiveRunsDialog(activeRuns);
      decision = decideCloseAction(activeRuns, choice);
    }
    if (decision.action !== "quit") {
      return;
    }
    let preserveDetachedWorkers = decision.preserveDetachedWorkers;
    if (inspected.inspectionFailed && !decision.cancelRuns) {
      logShell("Active-run inspection failed during exit; preserving detached workers by default.");
      preserveDetachedWorkers = true;
    }
    if (decision.cancelRuns && supervisor) {
      logShell(`Cancelling ${activeRuns.length} active background run(s) before exit.`);
      const cancelResults = await supervisor.cancelActiveRuns(activeRuns);
      const failed = cancelResults.filter((item) => !item.ok);
      if (failed.length > 0) {
        logShell(`Failed to cancel ${failed.length} background run(s): ${failed.map((f) => f.runId).join(", ")}`);
      }
    }
    if (supervisor) {
      logShell(
        `Stopping backend (preserveDetachedWorkers=${String(preserveDetachedWorkers)}).`,
      );
      await supervisor.stop({ preserveDetachedWorkers });
    }
    allowImmediateQuit = true;
    tray?.destroy();
    tray = null;
    app.quit();
  } catch (err) {
    logShell(`Error during guarded quit: ${err instanceof Error ? err.message : String(err)}`);
    allowImmediateQuit = true;
    app.quit();
  } finally {
    quitInProgress = false;
  }
};

const buildAppMenu = (): void => {
  const template: Electron.MenuItemConstructorOptions[] = [
    {
      label: "MSRyzen",
      submenu: [
        {
          label: "打开数据目录 / Open Data Directory",
          click: () => void shell.openPath(paths.dataDir),
        },
        {
          label: "查看日志 / View Logs",
          click: () => void openLogsLocation(),
        },
        {
          label: "定位工作区目录 / Reveal Workspace Runs",
          click: () => void revealActiveWorkspaceRuns(),
        },
        { type: "separator" },
        {
          label: "安全退出 / Safe Quit",
          accelerator: "CmdOrCtrl+Q",
          click: () => void performGuardedQuit(),
        },
      ],
    },
    { role: "editMenu" },
    { role: "viewMenu" },
    { role: "windowMenu" },
  ];
  Menu.setApplicationMenu(Menu.buildFromTemplate(template));
};

const setupTray = (): void => {
  if (tray || !fs.existsSync(TRAY_ICON)) {
    return;
  }
  try {
    tray = new Tray(nativeImage.createFromPath(TRAY_ICON));
    tray.setToolTip(APP_NAME);
    tray.setContextMenu(
      Menu.buildFromTemplate([
        { label: "显示主窗口 / Show MSRyzen", click: showMainWindow },
        { type: "separator" },
        {
          label: "打开数据目录 / Open Data Directory",
          click: () => void shell.openPath(paths.dataDir),
        },
        { label: "查看日志 / View Logs", click: () => void openLogsLocation() },
        {
          label: "定位工作区目录 / Reveal Workspace Runs",
          click: () => void revealActiveWorkspaceRuns(),
        },
        { type: "separator" },
        { label: "安全退出 / Safe Quit", click: () => void performGuardedQuit() },
      ]),
    );
    tray.on("click", showMainWindow);
    tray.on("double-click", showMainWindow);
  } catch (err) {
    logShell(`Tray initialization skipped: ${(err as Error).message}`);
  }
};

const showPreflightDialogs = async (checks: {
  gitBash: GitBashResult;
  upgradeLocks: UpgradeLockResult;
}): Promise<void> => {
  if (process.platform !== "win32" || !mainWindow || mainWindow.isDestroyed()) {
    return;
  }
  if (!checks.gitBash.found) {
    const res = await dialog.showMessageBox(mainWindow, {
      type: "warning",
      title: "未检测到 Git Bash / Git Bash Not Found",
      message: "未在本机检测到 Git Bash，部分 Shell 辅助命令可能不可用。",
      detail:
        "建议安装 Git for Windows（或将精简便携版 Git 放置于 payload/runtime/git）后重启应用。",
      buttons: ["前往下载 Git for Windows", "稍后提醒"],
      defaultId: 0,
      cancelId: 1,
    });
    if (res.response === 0) {
      openExternalIfSafe(GIT_FOR_WINDOWS_URL);
    }
  }
};

const runStartup = async (): Promise<void> => {
  if (startupRunning || quitInProgress) {
    return;
  }
  startupRunning = true;
  try {
    publishStatus({
      phase: "starting",
      message: "正在执行启动预检… / Running preflight checks...",
      error: null,
      notices: [],
    });

    if (app.isPackaged) {
      const bootstrapped = await ensurePayloadExtracted({
        resourcesPath: process.resourcesPath,
        dataDir: paths.dataDir,
        onStatus: (message) => publishStatus({ message }),
        onLog: logShell,
      });
      paths = applyPayloadRoot(paths, bootstrapped.payloadDir);
      if (quitInProgress || allowImmediateQuit) {
        return;
      }
    }

    const gitBash = detectGitBash(paths.bundledGitBash);
    const upgradeLocks = await checkUpgradeWorkerLocks(paths.installDir);

    const notices: SplashNotice[] = [];
    if (process.platform === "win32" && !gitBash.found) {
      notices.push({
        code: "GIT_BASH_MISSING",
        title: "未检测到 Git Bash",
        detail: `可从 ${GIT_FOR_WINDOWS_URL} 安装 Git for Windows。`,
      });
    }
    publishStatus({ notices });

    const port = await findFreeLoopbackPort(18980, 50);
    if (quitInProgress || allowImmediateQuit) {
      return;
    }
    publishStatus({ port, message: `正在启动本地服务（端口 ${port}）…` });

    if (supervisor) {
      await supervisor.stop({ preserveDetachedWorkers: true });
    }
    const nextSupervisor = new BackendSupervisor({
      paths,
      port,
      gitBashPath: gitBash.path,
      onStatus: (message) => publishStatus({ message }),
    });
    supervisor = nextSupervisor;

    await nextSupervisor.start();
    if (quitInProgress || allowImmediateQuit) {
      await nextSupervisor.stop({ preserveDetachedWorkers: true });
      return;
    }
    allowedPages.runtimeHttpOrigins.clear();
    allowedPages.runtimeHttpOrigins.add(nextSupervisor.baseUrl);
    publishStatus({ phase: "ready", message: "正在打开工作台… / Loading workbench..." });

    logShell(`Backend ready at ${nextSupervisor.baseUrl}; loading ${nextSupervisor.appUrl}`);
    if (mainWindow && !mainWindow.isDestroyed()) {
      await mainWindow.loadURL(nextSupervisor.appUrl);
    }
    void showPreflightDialogs({ gitBash, upgradeLocks }).catch((err: unknown) => {
      logShell(`Preflight dialog error: ${err instanceof Error ? err.message : String(err)}`);
    });
  } catch (err) {
    const message = err instanceof Error ? err.message : String(err);
    logShell(`Startup failed: ${message}`);
    publishStatus({
      phase: "failed",
      message: "启动失败 / Startup failed",
      error: message,
    });
  } finally {
    startupRunning = false;
  }
};

const handleIpc = (
  channel: string,
  scope: IpcScope,
  handler: (...args: unknown[]) => unknown,
): void => {
  ipcMain.handle(channel, (event: IpcMainInvokeEvent, ...args: unknown[]) => {
    checkSender(event, scope, allowedPages);
    return handler(...args);
  });
};

const registerIpcHandlers = (): void => {
  handleIpc("desktop:show-in-folder", "app", async (targetPath) => {
    const workspaces = supervisor ? await supervisor.listWorkspaces() : [];
    const allowedRoots = [paths.dataDir, ...workspaces.map((ws) => ws.path)];
    const validated = validateRevealTarget(targetPath, allowedRoots);
    shell.showItemInFolder(validated);
    return true;
  });
  handleIpc("desktop:open-data-dir", "app", async () => {
    await shell.openPath(paths.dataDir);
    return true;
  });
  handleIpc("desktop:open-logs", "app", async () => {
    await openLogsLocation();
    return true;
  });
  handleIpc("desktop:runtime-status", "app", () => ({ ...splashStatus }));
  handleIpc("desktop:retry-startup", "splash", () => {
    if (splashStatus.phase === "failed") {
      void runStartup();
    }
    return true;
  });
};

const persistWindowBounds = (): void => {
  if (!mainWindow || mainWindow.isDestroyed() || mainWindow.isMinimized() || mainWindow.isFullScreen()) {
    return;
  }
  const bounds = mainWindow.getNormalBounds();
  saveWindowState(windowStateFile(), {
    x: bounds.x,
    y: bounds.y,
    width: bounds.width,
    height: bounds.height,
    maximized: mainWindow.isMaximized(),
  });
};

const scheduleWindowSave = (): void => {
  clearTimeout(windowStateTimer);
  windowStateTimer = setTimeout(persistWindowBounds, 400);
};

const createMainWindow = (): void => {
  const saved = loadWindowState(windowStateFile());
  const workAreas = screen.getAllDisplays().map((d) => d.workArea);
  const geometry = resolveWindowState(saved, workAreas, screen.getPrimaryDisplay().workArea);

  mainWindow = new BrowserWindow({
    ...DEFAULT_WINDOW_SIZE,
    width: geometry.width,
    height: geometry.height,
    ...(geometry.x !== undefined && geometry.y !== undefined
      ? { x: geometry.x, y: geometry.y }
      : {}),
    minWidth: MIN_WINDOW_SIZE.width,
    minHeight: MIN_WINDOW_SIZE.height,
    show: false,
    title: APP_NAME,
    icon: fs.existsSync(APP_ICON) ? APP_ICON : undefined,
    webPreferences: {
      preload: path.resolve(__dirname, "..", "preload", "preload.js"),
      contextIsolation: true,
      nodeIntegration: false,
      nodeIntegrationInSubFrames: false,
      sandbox: true,
      webSecurity: true,
      allowRunningInsecureContent: false,
      webviewTag: false,
      devTools: !app.isPackaged,
    },
  });

  if (geometry.maximized) {
    mainWindow.maximize();
  }
  mainWindow.once("ready-to-show", () => {
    mainWindow?.show();
  });
  mainWindow.on("resize", scheduleWindowSave);
  mainWindow.on("move", scheduleWindowSave);
  mainWindow.on("maximize", persistWindowBounds);
  mainWindow.on("unmaximize", persistWindowBounds);
  mainWindow.on("close", (event) => {
    persistWindowBounds();
    if (allowImmediateQuit) {
      return;
    }
    event.preventDefault();
    void performGuardedQuit();
  });

  // web-contents-created attaches lockNavigation to every WebContents, avoiding duplicate handlers.
  void mainWindow.loadFile(SPLASH_FILE);
};

const bootstrap = (): void => {
  // Single-instance lock prevents two processes from competing on the same SQLite database.
  if (!app.requestSingleInstanceLock()) {
    app.quit();
    return;
  }
  ensureDataDirs(paths);

  app.on("web-contents-created", (_event, contents) => {
    lockNavigation(contents, allowedPages);
  });

  app.on("second-instance", () => {
    showMainWindow();
  });

  app.on("before-quit", (event) => {
    if (allowImmediateQuit) {
      return;
    }
    event.preventDefault();
    void performGuardedQuit().catch((err: unknown) => {
      logShell(`before-quit error: ${err instanceof Error ? err.message : String(err)}`);
    });
  });

  app.on("window-all-closed", () => {
    if (allowImmediateQuit) {
      app.quit();
    }
  });

  void app
    .whenReady()
    .then(() => {
      buildAppMenu();
      setupTray();
      registerIpcHandlers();
      createMainWindow();
      void runStartup().catch((err: unknown) => {
        logShell(`runStartup unhandled error: ${err instanceof Error ? err.message : String(err)}`);
      });
    })
    .catch((err: unknown) => {
      logShell(`whenReady error: ${err instanceof Error ? err.message : String(err)}`);
    });
};

bootstrap();
