import fs from "node:fs";
import path from "node:path";
import type { IpcMainInvokeEvent, WebContents } from "electron";

// Delay loading Electron so unit tests can import this module under plain Node.
const defaultOpenExternal = (url: string): Promise<void> =>
  (require("electron") as typeof import("electron")).shell.openExternal(url);

const DISALLOWED_RUNTIME_PREFIXES = ["/files"];
const LOOPBACK_HOSTS = new Set(["127.0.0.1", "localhost", "[::1]"]);
const URL_SCHEME_RE = /^[a-z][a-z0-9+.-]*:/i;
const UNC_OR_DEVICE_RE = /^[/\\]{2}/;

export interface AllowedPages {
  runtimeHttpOrigins: Set<string>;
  splashUrl: string;
}

export type IpcScope = "app" | "splash";

const parseHttpUrl = (rawUrl: string): URL | null => {
  try {
    const parsed = new URL(rawUrl);
    return parsed.protocol === "http:" ? parsed : null;
  } catch {
    return null;
  }
};

const stripQueryAndHash = (rawUrl: string): string => {
  const withoutHash = rawUrl.split("#")[0] ?? rawUrl;
  return withoutHash.split("?")[0] ?? withoutHash;
};

const decodePathnameFailClosed = (pathname: string): string | null => {
  try {
    return decodeURIComponent(pathname).toLowerCase();
  } catch {
    return null;
  }
};

const collectRuntimePorts = (allowed?: AllowedPages): Set<string> => {
  const ports = new Set<string>();
  if (!allowed) {
    return ports;
  }
  for (const origin of allowed.runtimeHttpOrigins) {
    const parsed = parseHttpUrl(origin);
    if (parsed) {
      ports.add(parsed.port || "80");
    }
  }
  return ports;
};

const isRuntimeLoopbackOrigin = (parsed: URL, allowed?: AllowedPages): boolean => {
  if (!allowed || parsed.protocol !== "http:") {
    return false;
  }
  if (allowed.runtimeHttpOrigins.has(`http://${parsed.host}`)) {
    return true;
  }
  if (!LOOPBACK_HOSTS.has(parsed.hostname.toLowerCase())) {
    return false;
  }
  return collectRuntimePorts(allowed).has(parsed.port || "80");
};

// Exclude /files (e.g. /files/html/*, including percent-encoded variants) so untrusted reports cannot access IPC.
export const isRuntimePage = (rawUrl: string, allowed: AllowedPages): boolean => {
  const parsed = parseHttpUrl(rawUrl);
  if (!parsed) {
    return false;
  }
  const origin = `http://${parsed.host}`;
  if (!allowed.runtimeHttpOrigins.has(origin)) {
    return false;
  }
  const decodedPath = decodePathnameFailClosed(parsed.pathname);
  if (decodedPath === null) {
    return false;
  }
  return !DISALLOWED_RUNTIME_PREFIXES.some(
    (prefix) => decodedPath === prefix || decodedPath.startsWith(`${prefix}/`),
  );
};

export const isSplashPage = (rawUrl: string, allowed: AllowedPages): boolean =>
  stripQueryAndHash(rawUrl) === allowed.splashUrl;

const isDisallowedRuntimeFileUrl = (parsed: URL, allowed?: AllowedPages): boolean => {
  if (!isRuntimeLoopbackOrigin(parsed, allowed)) {
    return false;
  }
  const decodedPath = decodePathnameFailClosed(parsed.pathname);
  if (decodedPath === null) {
    return true;
  }
  return DISALLOWED_RUNTIME_PREFIXES.some(
    (prefix) => decodedPath === prefix || decodedPath.startsWith(`${prefix}/`),
  );
};

// Allow https:// and strict loopback http:// links (no userinfo, no port 0, never app /files/*) in the host browser.
export const openExternalIfSafe = (
  rawUrl: string,
  openFn: (url: string) => unknown = defaultOpenExternal,
  allowed?: AllowedPages,
): boolean => {
  try {
    const parsed = new URL(rawUrl);
    if (parsed.username || parsed.password || parsed.port === "0") {
      return false;
    }
    const isHttps = parsed.protocol === "https:";
    const isLoopbackHttp =
      parsed.protocol === "http:" && LOOPBACK_HOSTS.has(parsed.hostname.toLowerCase());
    if (!isHttps && !isLoopbackHttp) {
      return false;
    }
    if (isDisallowedRuntimeFileUrl(parsed, allowed)) {
      return false;
    }
    void Promise.resolve(openFn(rawUrl)).catch(() => undefined);
    return true;
  } catch {
    return false;
  }
};

export const lockNavigation = (
  wc: WebContents,
  allowed: AllowedPages,
  openFn: (url: string) => unknown = defaultOpenExternal,
): void => {
  const guardMainNavigation = (event: { preventDefault(): void }, targetUrl: string): void => {
    if (isRuntimePage(targetUrl, allowed) || isSplashPage(targetUrl, allowed)) {
      return;
    }
    event.preventDefault();
    openExternalIfSafe(targetUrl, openFn, allowed);
  };

  wc.on("will-navigate", guardMainNavigation);
  wc.on("will-redirect", (event, targetUrl, _isInPlace, isMainFrame) => {
    if (isMainFrame === false) {
      return;
    }
    guardMainNavigation(event, targetUrl);
  });
  // Deny all popups so child windows can never spawn outside navigation/IPC hardening.
  wc.setWindowOpenHandler(({ url }) => {
    openExternalIfSafe(url, openFn, allowed);
    return { action: "deny" };
  });
  wc.on("will-attach-webview", (event) => {
    event.preventDefault();
  });
};

const normalizeForContainment = (value: string, platform: NodeJS.Platform): string => {
  const trimmed = value.replace(/[\\/]+$/, "");
  const normalized = platform === "win32" && /^[a-zA-Z]:$/.test(trimmed) ? `${trimmed}\\` : trimmed || value;
  return platform === "win32" ? normalized.toLowerCase() : normalized;
};

const isContainedPath = (target: string, root: string, platform: NodeJS.Platform): boolean => {
  const sep = platform === "win32" ? "\\" : "/";
  const normTarget = normalizeForContainment(target, platform);
  const normRoot = normalizeForContainment(root, platform);
  if (normTarget === normRoot) {
    return true;
  }
  const prefix = normRoot.endsWith(sep) ? normRoot : `${normRoot}${sep}`;
  return normTarget.startsWith(prefix);
};

const canonicalizePath = (
  rawPath: string,
  platform: NodeJS.Platform,
  realpathSyncFn: (p: string) => string,
): string => {
  const p = platform === "win32" ? path.win32 : path.posix;
  const resolved = p.resolve(rawPath);
  try {
    return realpathSyncFn(resolved);
  } catch {
    return resolved;
  }
};

// Fail-closed validation for desktop:show-in-folder preventing UNC/SMB hash leaks, device paths, and traversal.
export const validateRevealTarget = (
  rawPath: unknown,
  allowedRoots: readonly string[],
  options?: { platform?: NodeJS.Platform; realpathSync?: (p: string) => string },
): string => {
  if (typeof rawPath !== "string") {
    throw new Error("Target path must be a string.");
  }
  const trimmed = rawPath.trim();
  if (!trimmed || /[\u0000-\u001f\u007f]/.test(trimmed)) {
    throw new Error("Target path is empty or contains disallowed control characters.");
  }
  if (UNC_OR_DEVICE_RE.test(trimmed)) {
    throw new Error("UNC and device paths are forbidden.");
  }
  const platform = options?.platform ?? process.platform;
  const isWinDrive = platform === "win32" && /^[a-zA-Z]:[\\/]/.test(trimmed);
  if (!isWinDrive && URL_SCHEME_RE.test(trimmed)) {
    throw new Error("URL schemes are not valid filesystem paths.");
  }
  const p = platform === "win32" ? path.win32 : path.posix;
  if (!p.isAbsolute(trimmed)) {
    throw new Error("Target path must be an absolute filesystem path.");
  }
  const realpathSyncFn = options?.realpathSync ?? fs.realpathSync;
  const canonicalTarget = canonicalizePath(trimmed, platform, realpathSyncFn);
  const canonicalRoots = allowedRoots
    .filter((root) => typeof root === "string" && root.trim().length > 0)
    .map((root) => canonicalizePath(root, platform, realpathSyncFn));
  if (!canonicalRoots.some((root) => isContainedPath(canonicalTarget, root, platform))) {
    throw new Error("Target path is outside allowed MSRyzen workspace and data directories.");
  }
  return canonicalTarget;
};

export const checkSender = (
  event: IpcMainInvokeEvent,
  scope: IpcScope,
  allowed: AllowedPages,
): void => {
  const frame = event.senderFrame;
  const senderUrl = frame?.url ?? "";
  const isTopLevel = Boolean(frame) && frame?.parent === null;
  if (!isTopLevel) {
    throw new Error("Forbidden IPC sender: non-top-level frame.");
  }
  const permitted =
    scope === "splash"
      ? isSplashPage(senderUrl, allowed)
      : isRuntimePage(senderUrl, allowed) || isSplashPage(senderUrl, allowed);
  if (!permitted) {
    throw new Error(`Forbidden IPC sender origin for scope "${scope}".`);
  }
};
