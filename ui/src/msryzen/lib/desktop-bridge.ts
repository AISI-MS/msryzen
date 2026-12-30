export interface MsryzenDesktopBridge {
  isDesktop: true;
  showInFolder: (targetPath: string) => Promise<boolean>;
  openDataDir: () => Promise<boolean>;
  openLogs: () => Promise<boolean>;
  runtimeStatus: () => Promise<unknown>;
  retryStartup: () => Promise<boolean>;
  onSplashStatus: (callback: (status: unknown) => void) => () => void;
}

type WindowWithDesktopBridge = Window & {
  msryzenDesktop?: Partial<MsryzenDesktopBridge>;
};

export const getDesktopBridge = (): MsryzenDesktopBridge | null => {
  if (typeof window === "undefined") {
    return null;
  }
  const candidate = (window as WindowWithDesktopBridge).msryzenDesktop;
  if (
    !candidate ||
    candidate.isDesktop !== true ||
    typeof candidate.showInFolder !== "function"
  ) {
    return null;
  }
  return candidate as MsryzenDesktopBridge;
};

export const joinHostPath = (
  workspacePath: string,
  relPath?: string | null
): string => {
  const separator = workspacePath.includes("\\") ? "\\" : "/";
  const trimmedRoot = workspacePath.replace(/[\\/]+$/, "");
  const isWinDriveRoot = /^[a-zA-Z]:$/.test(trimmedRoot);
  const rootForEmpty = isWinDriveRoot
    ? `${trimmedRoot}\\`
    : trimmedRoot || workspacePath;
  if (!relPath || relPath === "/") {
    return rootForEmpty;
  }
  const segments = relPath
    .replace(/\\/g, "/")
    .replace(/^\/+/, "")
    .split("/")
    .filter((segment) => segment.length > 0 && segment !== ".");
  if (segments.some((segment) => segment === "..")) {
    throw new Error("Relative path must not traverse outside the workspace.");
  }
  if (segments.length === 0) {
    return rootForEmpty;
  }
  const prefix = isWinDriveRoot ? `${trimmedRoot}\\` : `${trimmedRoot}${separator}`;
  return `${prefix}${segments.join(separator)}`;
};
