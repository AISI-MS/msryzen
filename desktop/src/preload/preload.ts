import { contextBridge, ipcRenderer } from "electron";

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

export interface MsryzenDesktopBridge {
  isDesktop: true;
  showInFolder: (targetPath: string) => Promise<boolean>;
  openDataDir: () => Promise<boolean>;
  openLogs: () => Promise<boolean>;
  runtimeStatus: () => Promise<SplashStatus>;
  retryStartup: () => Promise<boolean>;
  onSplashStatus: (callback: (status: SplashStatus) => void) => () => void;
}

const desktopBridge: MsryzenDesktopBridge = {
  isDesktop: true,
  showInFolder: (targetPath: string) =>
    ipcRenderer.invoke("desktop:show-in-folder", targetPath) as Promise<boolean>,
  openDataDir: () => ipcRenderer.invoke("desktop:open-data-dir") as Promise<boolean>,
  openLogs: () => ipcRenderer.invoke("desktop:open-logs") as Promise<boolean>,
  runtimeStatus: () => ipcRenderer.invoke("desktop:runtime-status") as Promise<SplashStatus>,
  retryStartup: () => ipcRenderer.invoke("desktop:retry-startup") as Promise<boolean>,
  onSplashStatus: (callback: (status: SplashStatus) => void) => {
    const listener = (_event: Electron.IpcRendererEvent, status: SplashStatus): void => {
      callback(status);
    };
    ipcRenderer.on("desktop:splash-status", listener);
    return () => {
      ipcRenderer.removeListener("desktop:splash-status", listener);
    };
  },
};

contextBridge.exposeInMainWorld("msryzenDesktop", desktopBridge);
