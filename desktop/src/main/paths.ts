import fs from "node:fs";
import os from "node:os";
import path from "node:path";

export interface DesktopPaths {
  dataDir: string;
  logsDir: string;
  backendLogFile: string;
  shellLogFile: string;
  installDir: string;
  appRoot: string;
  pythonExe: string;
  bundledGitBash: string;
  uiDistDir: string;
}

export interface ResolveDataDirOptions {
  env?: NodeJS.ProcessEnv;
  platform?: NodeJS.Platform;
  homeDir?: string;
}

export interface ResolveAppPathsOptions extends ResolveDataDirOptions {
  isPackaged?: boolean;
  resourcesPath?: string;
  repoRoot?: string;
  existsSync?: (target: string) => boolean;
}

const pathModuleFor = (platform: NodeJS.Platform): typeof path.posix =>
  platform === "win32" ? path.win32 : path.posix;

export const resolveDataDir = (options: ResolveDataDirOptions = {}): string => {
  const env = options.env ?? process.env;
  const platform = options.platform ?? process.platform;
  const homeDir = options.homeDir ?? os.homedir();
  const p = pathModuleFor(platform);

  const override = env.MSRYZEN_DATA_DIR?.trim();
  if (override) {
    return p.resolve(override);
  }
  if (platform === "win32") {
    const appData = env.APPDATA?.trim() || p.join(homeDir, "AppData", "Roaming");
    return p.join(appData, "MSRyzen");
  }
  const xdgData = env.XDG_DATA_HOME?.trim() || p.join(homeDir, ".local", "share");
  return p.join(xdgData, "msryzen");
};

const resolvePythonExe = (opts: {
  isPackaged: boolean;
  resourcesPath: string;
  repoRoot: string;
  platform: NodeJS.Platform;
  env: NodeJS.ProcessEnv;
  existsSync: (target: string) => boolean;
}): string => {
  const p = pathModuleFor(opts.platform);
  const explicit = opts.env.MSRYZEN_PYTHON?.trim();
  if (explicit) {
    return explicit;
  }
  if (opts.isPackaged) {
    const rel = opts.platform === "win32" ? ["python.exe"] : ["bin", "python3"];
    return p.join(opts.resourcesPath, "payload", "runtime", "python", ...rel);
  }
  const venvCandidate =
    opts.platform === "win32"
      ? p.join(opts.repoRoot, ".venv", "Scripts", "python.exe")
      : p.join(opts.repoRoot, ".venv", "bin", "python");
  if (opts.existsSync(venvCandidate)) {
    return venvCandidate;
  }
  return opts.platform === "win32" ? "python" : "python3";
};

const resolveUiDistDir = (opts: {
  appRoot: string;
  isPackaged: boolean;
  platform: NodeJS.Platform;
  existsSync: (target: string) => boolean;
}): string => {
  const p = pathModuleFor(opts.platform);
  const packagedUi = p.join(opts.appRoot, "ui-out");
  const devUi = p.join(opts.appRoot, "ui", "out");
  if (opts.existsSync(p.join(packagedUi, "index.html"))) {
    return packagedUi;
  }
  if (opts.existsSync(p.join(devUi, "index.html"))) {
    return devUi;
  }
  return opts.isPackaged ? packagedUi : devUi;
};

export const resolveAppPaths = (options: ResolveAppPathsOptions = {}): DesktopPaths => {
  const env = options.env ?? process.env;
  const platform = options.platform ?? process.platform;
  const isPackaged = options.isPackaged ?? false;
  const existsSync = options.existsSync ?? fs.existsSync;
  const p = pathModuleFor(platform);

  // Compiled output lives at desktop/dist/src/main, four levels under the repository root.
  const defaultRepoRoot = p.resolve(__dirname, "..", "..", "..", "..");
  const repoRoot = options.repoRoot ?? defaultRepoRoot;
  const resourcesPath = options.resourcesPath ?? p.join(repoRoot, "desktop");

  const dataDir = resolveDataDir({ env, platform, homeDir: options.homeDir });
  const logsDir = p.join(dataDir, "logs");
  const installDir = isPackaged ? p.dirname(resourcesPath) : repoRoot;
  const appRoot = isPackaged ? p.join(resourcesPath, "payload", "app") : repoRoot;
  const pythonExe = resolvePythonExe({
    isPackaged,
    resourcesPath,
    repoRoot,
    platform,
    env,
    existsSync,
  });
  const bundledGitBash = p.join(
    resourcesPath,
    "payload",
    "runtime",
    "git",
    "usr",
    "bin",
    "bash.exe",
  );
  const uiDistDir = resolveUiDistDir({ appRoot, isPackaged, platform, existsSync });

  return {
    dataDir,
    logsDir,
    backendLogFile: p.join(logsDir, "backend.log"),
    shellLogFile: p.join(logsDir, "shell.log"),
    installDir,
    appRoot,
    pythonExe,
    bundledGitBash,
    uiDistDir,
  };
};

export const applyPayloadRoot = (
  paths: DesktopPaths,
  payloadDir: string,
  options: { platform?: NodeJS.Platform; env?: NodeJS.ProcessEnv } = {},
): DesktopPaths => {
  const platform = options.platform ?? process.platform;
  const env = options.env ?? process.env;
  const p = pathModuleFor(platform);
  const explicitPython = env.MSRYZEN_PYTHON?.trim();
  const pyRel = platform === "win32" ? ["python.exe"] : ["bin", "python3"];
  const appRoot = p.join(payloadDir, "app");
  return {
    ...paths,
    appRoot,
    pythonExe: explicitPython || p.join(payloadDir, "runtime", "python", ...pyRel),
    bundledGitBash: p.join(payloadDir, "runtime", "git", "usr", "bin", "bash.exe"),
    uiDistDir: p.join(appRoot, "ui-out"),
  };
};

export const ensureDataDirs = (paths: DesktopPaths): void => {
  fs.mkdirSync(paths.dataDir, { recursive: true });
  fs.mkdirSync(paths.logsDir, { recursive: true });
};
