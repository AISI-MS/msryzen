import { execFile as nodeExecFile } from "node:child_process";
import fs from "node:fs";
import path from "node:path";

export const GIT_FOR_WINDOWS_URL = "https://git-scm.com/downloads/win";

export interface GitBashResult {
  found: boolean;
  path: string | null;
  bundled: boolean;
}

export interface LockedWorkerProcess {
  pid: number;
  executablePath: string;
  commandLine: string;
}

export interface UpgradeLockResult {
  locked: boolean;
  processes: LockedWorkerProcess[];
}

export type ExecFileFn = (
  file: string,
  args: string[],
  options?: { timeout?: number; windowsHide?: boolean },
) => Promise<{ stdout: string; stderr: string }>;

export const resolveWindowsPowerShell = (env: NodeJS.ProcessEnv = process.env): string => {
  const systemRoot = (env.SystemRoot ?? env.SYSTEMROOT)?.trim() || "C:\\Windows";
  const candidate = path.win32.join(
    systemRoot,
    "System32",
    "WindowsPowerShell",
    "v1.0",
    "powershell.exe",
  );
  return fs.existsSync(candidate) ? candidate : "powershell.exe";
};

const defaultExecFile: ExecFileFn = (file, args, options) =>
  new Promise((resolve, reject) => {
    nodeExecFile(
      file,
      args,
      {
        timeout: options?.timeout ?? 5000,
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

const windowsGitBashCandidates = (env: NodeJS.ProcessEnv): string[] => {
  const candidates: string[] = [];
  const envBash = env.MSRYZEN_BASH?.trim();
  if (envBash) {
    candidates.push(envBash);
  }
  const programFiles = env.ProgramFiles?.trim();
  if (programFiles) {
    candidates.push(path.win32.join(programFiles, "Git", "usr", "bin", "bash.exe"));
    candidates.push(path.win32.join(programFiles, "Git", "bin", "bash.exe"));
  }
  const programFilesX86 = env["ProgramFiles(x86)"]?.trim();
  if (programFilesX86) {
    candidates.push(path.win32.join(programFilesX86, "Git", "usr", "bin", "bash.exe"));
    candidates.push(path.win32.join(programFilesX86, "Git", "bin", "bash.exe"));
  }
  const localAppData = env.LOCALAPPDATA?.trim();
  if (localAppData) {
    candidates.push(path.win32.join(localAppData, "Programs", "Git", "usr", "bin", "bash.exe"));
  }
  candidates.push(
    "C:\\Program Files\\Git\\usr\\bin\\bash.exe",
    "C:\\Program Files\\Git\\bin\\bash.exe",
    "C:\\Program Files (x86)\\Git\\usr\\bin\\bash.exe",
    "C:\\Program Files (x86)\\Git\\bin\\bash.exe",
  );
  return [...new Set(candidates)];
};

export interface DetectGitBashOptions {
  platform?: NodeJS.Platform;
  env?: NodeJS.ProcessEnv;
  existsSync?: (target: string) => boolean;
}

export const detectGitBash = (
  bundledPath: string,
  options: DetectGitBashOptions = {},
): GitBashResult => {
  const platform = options.platform ?? process.platform;
  const env = options.env ?? process.env;
  const existsSync = options.existsSync ?? fs.existsSync;

  if (bundledPath && existsSync(bundledPath)) {
    return { found: true, path: bundledPath, bundled: true };
  }
  if (platform === "win32") {
    for (const candidate of windowsGitBashCandidates(env)) {
      if (existsSync(candidate)) {
        return { found: true, path: candidate, bundled: false };
      }
    }
    return { found: false, path: null, bundled: false };
  }
  for (const posixBash of ["/bin/bash", "/usr/bin/bash"]) {
    if (existsSync(posixBash)) {
      return { found: true, path: posixBash, bundled: false };
    }
  }
  return { found: false, path: null, bundled: false };
};

export interface PreflightExecOptions {
  platform?: NodeJS.Platform;
  env?: NodeJS.ProcessEnv;
  execFile?: ExecFileFn;
}

const normalizeWinPath = (raw: string): string =>
  raw.replace(/\//g, "\\").replace(/\\+$/, "").toLowerCase();

const parseCimProcessList = (rawStdout: string): LockedWorkerProcess[] => {
  const trimmed = rawStdout.trim();
  if (!trimmed) {
    return [];
  }
  const parsed: unknown = JSON.parse(trimmed);
  const items = Array.isArray(parsed) ? parsed : [parsed];
  const out: LockedWorkerProcess[] = [];
  for (const item of items) {
    if (!item || typeof item !== "object") {
      continue;
    }
    const rec = item as Record<string, unknown>;
    const pid = typeof rec.ProcessId === "number" ? rec.ProcessId : Number(rec.ProcessId);
    const executablePath = typeof rec.ExecutablePath === "string" ? rec.ExecutablePath : "";
    const commandLine = typeof rec.CommandLine === "string" ? rec.CommandLine : "";
    if (Number.isInteger(pid) && pid > 0) {
      out.push({ pid, executablePath, commandLine });
    }
  }
  return out;
};

const WORKER_CMD_RE = /(?:worker\.py|msryzen\.runtime\.worker)/i;

export const checkUpgradeWorkerLocks = async (
  installDir: string,
  options: PreflightExecOptions = {},
): Promise<UpgradeLockResult> => {
  const platform = options.platform ?? process.platform;
  if (platform !== "win32" || !installDir.trim()) {
    return { locked: false, processes: [] };
  }
  const execFile = options.execFile ?? defaultExecFile;
  const psCommand =
    "Get-CimInstance Win32_Process -Filter \"Name='python.exe' OR Name='pythonw.exe'\" " +
    "| Select-Object ProcessId,ExecutablePath,CommandLine | ConvertTo-Json -Compress";
  try {
    const { stdout } = await execFile(
      resolveWindowsPowerShell(options.env ?? process.env),
      ["-NoProfile", "-NonInteractive", "-Command", psCommand],
      { timeout: 6000, windowsHide: true },
    );
    const normalizedRoot = normalizeWinPath(installDir);
    const processes = parseCimProcessList(stdout).filter((proc) => {
      const exeNorm = normalizeWinPath(proc.executablePath);
      const inInstallDir =
        exeNorm === normalizedRoot || exeNorm.startsWith(`${normalizedRoot}\\`);
      return inInstallDir && WORKER_CMD_RE.test(proc.commandLine);
    });
    return { locked: processes.length > 0, processes };
  } catch {
    // Fail-open when CIM query is unavailable or restricted.
    return { locked: false, processes: [] };
  }
};
