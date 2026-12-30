import { execFile as nodeExecFile } from "node:child_process";
import crypto from "node:crypto";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { resolveWindowsPowerShell } from "./preflight";

export const PAYLOAD_ARCHIVE_NAME = "payload.zip";
export const PAYLOAD_HASH_NAME = "payload.sha256";
export const PAYLOAD_READY_MARKER = ".payload-ready";

export type BootstrapExecFn = (
  file: string,
  args: string[],
  options: { timeout?: number; windowsHide?: boolean; env?: NodeJS.ProcessEnv },
) => Promise<{ stdout: string; stderr: string }>;

export interface PayloadBootstrapOptions {
  resourcesPath: string;
  dataDir: string;
  platform?: NodeJS.Platform;
  env?: NodeJS.ProcessEnv;
  onStatus?: (message: string) => void;
  onLog?: (message: string) => void;
  execFile?: BootstrapExecFn;
}

export interface PayloadBootstrapResult {
  payloadDir: string;
  extracted: boolean;
  inPlace: boolean;
}

const defaultExecFile: BootstrapExecFn = (file, args, options) =>
  new Promise((resolve, reject) => {
    nodeExecFile(
      file,
      args,
      {
        timeout: options.timeout ?? 180_000,
        windowsHide: options.windowsHide ?? true,
        env: options.env ?? process.env,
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

const computeFileSha256 = (filePath: string): Promise<string> =>
  new Promise((resolve, reject) => {
    const hash = crypto.createHash("sha256");
    const stream = fs.createReadStream(filePath);
    stream.on("data", (chunk) => hash.update(chunk));
    stream.on("error", reject);
    stream.on("end", () => resolve(hash.digest("hex")));
  });

const isDirectoryWritable = (dirPath: string): boolean => {
  const probe = path.join(dirPath, `.write-probe-${process.pid}-${Date.now()}`);
  try {
    fs.writeFileSync(probe, "ok", "utf8");
    fs.unlinkSync(probe);
    return true;
  } catch {
    return false;
  }
};

const resolveWindowsTar = (env: NodeJS.ProcessEnv): string | null => {
  const systemRoot = (env.SystemRoot ?? env.SYSTEMROOT)?.trim() || "C:\\Windows";
  const candidate = path.win32.join(systemRoot, "System32", "tar.exe");
  return fs.existsSync(candidate) ? candidate : null;
};

const resolveFallbackPayloadDir = (
  hash: string,
  options: PayloadBootstrapOptions,
  platform: NodeJS.Platform,
): string => {
  const env = options.env ?? process.env;
  const shortHash = hash.slice(0, 12);
  if (platform === "win32") {
    const localBase = env.LOCALAPPDATA?.trim() || path.join(os.homedir(), "AppData", "Local");
    return path.join(localBase, "MSRyzen", "payload", shortHash);
  }
  return path.join(options.dataDir, "payload", shortHash);
};

const hasRequiredPayloadFiles = (rootDir: string, platform: NodeJS.Platform): boolean => {
  const uiIndex = path.join(rootDir, "app", "ui-out", "index.html");
  const pyExe =
    platform === "win32"
      ? path.join(rootDir, "runtime", "python", "python.exe")
      : path.join(rootDir, "runtime", "python", "bin", "python3");
  return fs.existsSync(uiIndex) && fs.existsSync(pyExe);
};

const readReadyMarker = (rootDir: string): string | null => {
  const marker = path.join(rootDir, PAYLOAD_READY_MARKER);
  if (!fs.existsSync(marker)) {
    return null;
  }
  try {
    return fs.readFileSync(marker, "utf8").trim().toLowerCase();
  } catch {
    return null;
  }
};

const cleanupStaleDirs = (parentDir: string, prefixes: string[]): void => {
  if (!fs.existsSync(parentDir)) {
    return;
  }
  for (const name of fs.readdirSync(parentDir)) {
    if (!prefixes.some((pref) => name.startsWith(pref))) {
      continue;
    }
    try {
      fs.rmSync(path.join(parentDir, name), { recursive: true, force: true });
    } catch {
      // Best-effort cleanup of stale staging/backup folders.
    }
  }
};

interface ExtractParams {
  archivePath: string;
  destDir: string;
  platform: NodeJS.Platform;
  env: NodeJS.ProcessEnv;
  execFile: BootstrapExecFn;
  onLog?: (message: string) => void;
}

const extractZipArchive = async (params: ExtractParams): Promise<void> => {
  const { archivePath, destDir, platform, env, execFile, onLog } = params;
  if (platform === "win32") {
    const tarExe = resolveWindowsTar(env);
    if (tarExe) {
      try {
        await execFile(tarExe, ["-xf", archivePath, "-C", destDir], {
          timeout: 180_000,
          windowsHide: true,
          env,
        });
        return;
      } catch (err) {
        onLog?.(
          `Native tar.exe unpack fell back to .NET ZipFile: ${err instanceof Error ? err.message : String(err)}`,
        );
        // Clean partial tar output before fallback extractor runs.
        fs.rmSync(destDir, { recursive: true, force: true });
        fs.mkdirSync(destDir, { recursive: true });
      }
    }
    const psExe = resolveWindowsPowerShell(env);
    const psScript =
      "Add-Type -AssemblyName System.IO.Compression.FileSystem; " +
      "[System.IO.Compression.ZipFile]::ExtractToDirectory($env:MSRYZEN_ZIP_SRC, $env:MSRYZEN_ZIP_DST)";
    await execFile(psExe, ["-NoProfile", "-NonInteractive", "-Command", psScript], {
      timeout: 240_000,
      windowsHide: true,
      env: { ...env, MSRYZEN_ZIP_SRC: archivePath, MSRYZEN_ZIP_DST: destDir },
    });
    return;
  }

  await execFile("unzip", ["-oq", archivePath, "-d", destDir], {
    timeout: 180_000,
    windowsHide: true,
    env,
  });
};

const swapPayloadDirs = (stagingDir: string, targetRoot: string): void => {
  const stamp = `${process.pid}-${Date.now()}`;
  const movedOld: Array<{ live: string; backup: string }> = [];
  const subdirs = ["app", "runtime"];
  try {
    for (const sub of subdirs) {
      const live = path.join(targetRoot, sub);
      if (fs.existsSync(live)) {
        const backup = path.join(targetRoot, `.old-${sub}-${stamp}`);
        fs.renameSync(live, backup);
        movedOld.push({ live, backup });
      }
    }
    for (const sub of subdirs) {
      fs.renameSync(path.join(stagingDir, sub), path.join(targetRoot, sub));
    }
  } catch (err) {
    // Roll back previous installation directories if atomic swap fails midway.
    for (const sub of subdirs) {
      const live = path.join(targetRoot, sub);
      if (fs.existsSync(live)) {
        fs.rmSync(live, { recursive: true, force: true });
      }
    }
    for (const item of movedOld) {
      if (fs.existsSync(item.backup) && !fs.existsSync(item.live)) {
        fs.renameSync(item.backup, item.live);
      }
    }
    throw err;
  }
  for (const item of movedOld) {
    try {
      fs.rmSync(item.backup, { recursive: true, force: true });
    } catch {
      // Ignore locked leftover backup; cleaned up on next startup.
    }
  }
};

const verifyArchiveIntegrity = async (
  archivePath: string,
  hashFilePath: string,
): Promise<string> => {
  const actualHash = (await computeFileSha256(archivePath)).toLowerCase();
  if (!fs.existsSync(hashFilePath)) {
    return actualHash;
  }
  const expectedHash = fs.readFileSync(hashFilePath, "utf8").trim().split(/\s+/)[0]?.toLowerCase() ?? "";
  if (!expectedHash || expectedHash !== actualHash) {
    throw new Error(
      `安装包运行环境校验失败（SHA-256 不匹配），请重新解压或重新下载安装包。` +
        ` / Payload integrity mismatch (expected ${expectedHash || "missing"}, got ${actualHash}).`,
    );
  }
  return actualHash;
};

export const ensurePayloadExtracted = async (
  options: PayloadBootstrapOptions,
): Promise<PayloadBootstrapResult> => {
  const platform = options.platform ?? process.platform;
  const env = options.env ?? process.env;
  const execFile = options.execFile ?? defaultExecFile;
  const defaultPayloadDir = path.join(options.resourcesPath, "payload");
  const archivePath = path.join(defaultPayloadDir, PAYLOAD_ARCHIVE_NAME);

  if (!fs.existsSync(archivePath)) {
    return { payloadDir: defaultPayloadDir, extracted: false, inPlace: true };
  }

  options.onStatus?.(
    "正在校验并首次准备运行环境（仅首次启动，约需数秒）… / Preparing runtime (first launch only)...",
  );
  const hashFilePath = path.join(defaultPayloadDir, PAYLOAD_HASH_NAME);
  const actualHash = await verifyArchiveIntegrity(archivePath, hashFilePath);

  const inPlace = isDirectoryWritable(defaultPayloadDir);
  const targetRoot = inPlace
    ? defaultPayloadDir
    : resolveFallbackPayloadDir(actualHash, options, platform);
  fs.mkdirSync(targetRoot, { recursive: true });

  if (readReadyMarker(targetRoot) === actualHash && hasRequiredPayloadFiles(targetRoot, platform)) {
    if (inPlace) {
      fs.rmSync(archivePath, { force: true });
      fs.rmSync(hashFilePath, { force: true });
    }
    return { payloadDir: targetRoot, extracted: false, inPlace };
  }

  cleanupStaleDirs(targetRoot, [".unpack-", ".old-"]);
  const stagingDir = path.join(targetRoot, `.unpack-${process.pid}-${Date.now()}`);
  fs.mkdirSync(stagingDir, { recursive: true });

  const startedAt = Date.now();
  try {
    options.onStatus?.(
      "正在首次解压运行环境（约 5 秒）… / Extracting runtime environment (first launch only)...",
    );
    await extractZipArchive({ archivePath, destDir: stagingDir, platform, env, execFile, onLog: options.onLog });
    if (!hasRequiredPayloadFiles(stagingDir, platform)) {
      throw new Error(
        "运行环境解压结果不完整（缺少 python 或前端资源）。 / Extracted payload is missing required runtime files.",
      );
    }
    swapPayloadDirs(stagingDir, targetRoot);
    fs.writeFileSync(path.join(targetRoot, PAYLOAD_READY_MARKER), `${actualHash}\n`, "utf8");
  } finally {
    try {
      fs.rmSync(stagingDir, { recursive: true, force: true });
    } catch {
      // Best-effort cleanup of staging directory.
    }
  }

  if (inPlace) {
    // Reclaim archive disk space once in-place extraction and ready marker are committed.
    try {
      fs.rmSync(archivePath, { force: true });
      fs.rmSync(hashFilePath, { force: true });
    } catch (err) {
      options.onLog?.(
        `Could not remove payload archive after unpack: ${err instanceof Error ? err.message : String(err)}`,
      );
    }
  }

  const elapsedSec = ((Date.now() - startedAt) / 1000).toFixed(2);
  options.onLog?.(`Prepared runtime payload in ${elapsedSec}s at ${targetRoot} (inPlace=${String(inPlace)})`);
  return { payloadDir: targetRoot, extracted: true, inPlace };
};
