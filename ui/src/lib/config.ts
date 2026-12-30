import { getDesktopBridge } from "@/msryzen/lib/desktop-bridge";

export interface StandaloneConfig {
  deploymentUrl: string;
  assistantId: string;
  langsmithApiKey?: string;
}

const CONFIG_KEY = "deep-agent-config";

export const DEFAULT_LOCAL_CONFIG: StandaloneConfig = {
  deploymentUrl: "http://127.0.0.1:18980",
  assistantId: "deepagent",
};

export const CONFIG_UPDATED_EVENT = "msryzen:config-updated";

function defaultDeploymentUrl(): string {
  if (typeof window === "undefined") {
    return DEFAULT_LOCAL_CONFIG.deploymentUrl;
  }
  const { protocol, port, origin } = window.location;
  // Same-origin static export hosting serves API and UI on the same port; dev mode runs UI on :18981.
  if (
    (protocol === "http:" || protocol === "https:") &&
    (getDesktopBridge()?.isDesktop || port !== "18981")
  ) {
    return origin;
  }
  return DEFAULT_LOCAL_CONFIG.deploymentUrl;
}

export function getConfig(): StandaloneConfig | null {
  if (typeof window === "undefined") return null;

  const fallbackConfig: StandaloneConfig = {
    deploymentUrl: defaultDeploymentUrl(),
    assistantId: DEFAULT_LOCAL_CONFIG.assistantId,
  };

  const stored = localStorage.getItem(CONFIG_KEY);
  if (!stored) return fallbackConfig;

  try {
    const parsed = JSON.parse(stored) as Partial<StandaloneConfig> | null;
    if (!parsed || typeof parsed !== "object") {
      return fallbackConfig;
    }
    return {
      deploymentUrl: parsed.deploymentUrl || fallbackConfig.deploymentUrl,
      assistantId: parsed.assistantId || fallbackConfig.assistantId,
      ...(parsed.langsmithApiKey
        ? { langsmithApiKey: parsed.langsmithApiKey }
        : {}),
    };
  } catch {
    return fallbackConfig;
  }
}

export function saveConfig(config: StandaloneConfig): void {
  if (typeof window === "undefined") return;
  localStorage.setItem(CONFIG_KEY, JSON.stringify(config));
  window.dispatchEvent(new Event(CONFIG_UPDATED_EVENT));
}
