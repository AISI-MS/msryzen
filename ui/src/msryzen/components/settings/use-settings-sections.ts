"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { toast } from "sonner";
import {
  deleteUserPlugin,
  fetchSettings,
  installTool,
  refreshTools,
  updateSettings,
} from "@/msryzen/api/client";
import {
  type SettingsTranslator,
  useSettingsMessages,
} from "@/msryzen/i18n/settings-messages";
import type {
  PluginProbeStatus,
  SettingsUpdatePayload,
  SettingsView,
  ToolInstallProgress,
} from "@/msryzen/types";

type ExtendedSettingsPayload = SettingsUpdatePayload & {
  clear_api_key?: boolean;
};

const formatError = (err: unknown): string =>
  err instanceof Error ? err.message : String(err);

const parseMaxTokens = (
  raw: string
): { valid: boolean; value: number | null } => {
  const trimmed = raw.trim();
  if (!trimmed) return { valid: true, value: null };
  if (!/^\d+$/.test(trimmed)) return { valid: false, value: null };
  const parsed = Number.parseInt(trimmed, 10);
  if (!Number.isSafeInteger(parsed) || parsed <= 0) {
    return { valid: false, value: null };
  }
  return { valid: true, value: parsed };
};

const cleanLocations = (
  locations: Record<string, string>
): Record<string, string> => {
  const cleaned: Record<string, string> = {};
  for (const [key, value] of Object.entries(locations)) {
    const trimmed = value.trim();
    if (trimmed) cleaned[key] = trimmed;
  }
  return cleaned;
};

const omitKey = (
  record: Record<string, string>,
  key: string
): Record<string, string> => {
  if (!(key in record)) return record;
  const next = { ...record };
  delete next[key];
  return next;
};

const useModelSection = (deploymentUrl: string, ts: SettingsTranslator) => {
  const [model, setModel] = useState("");
  const [baseUrl, setBaseUrl] = useState("");
  const [apiKey, setApiKey] = useState("");
  const [hasApiKey, setHasApiKey] = useState(false);
  const [apiKeyMasked, setApiKeyMasked] = useState<string | null>(null);
  const [maxInputTokens, setMaxInputTokens] = useState("");
  const [savingModel, setSavingModel] = useState(false);
  const [clearingKey, setClearingKey] = useState(false);
  const [modelError, setModelError] = useState<string | null>(null);
  const [loadRevision, setLoadRevision] = useState(0);

  const applyModelView = useCallback((view: SettingsView) => {
    setModel(view.model);
    setBaseUrl(view.base_url ?? "");
    setApiKey("");
    setHasApiKey(view.has_api_key);
    setApiKeyMasked(view.api_key_masked ?? null);
    setMaxInputTokens(
      view.max_input_tokens != null ? String(view.max_input_tokens) : ""
    );
    setLoadRevision((prev) => prev + 1);
  }, []);

  const handleSaveModel = async () => {
    if (!deploymentUrl) return;
    const tokens = parseMaxTokens(maxInputTokens);
    if (!tokens.valid) {
      setModelError(ts("model.invalidMaxTokens"));
      return;
    }
    const payload: SettingsUpdatePayload = {
      model: model.trim(),
      base_url: baseUrl.trim() || null,
      max_input_tokens: tokens.value,
    };
    if (apiKey.trim()) payload.api_key = apiKey.trim();

    setSavingModel(true);
    setModelError(null);
    try {
      applyModelView(await updateSettings(deploymentUrl, payload));
      toast.success(ts("model.saved"));
    } catch (err) {
      const msg = ts("model.saveFailed", { error: formatError(err) });
      setModelError(msg);
      toast.error(msg);
    } finally {
      setSavingModel(false);
    }
  };

  const handleClearApiKey = async () => {
    if (!deploymentUrl) return;
    const payload: ExtendedSettingsPayload = { clear_api_key: true };
    setClearingKey(true);
    setModelError(null);
    try {
      applyModelView(await updateSettings(deploymentUrl, payload));
      toast.success(ts("model.apiKeyCleared"));
    } catch (err) {
      const msg = ts("model.apiKeyClearFailed", { error: formatError(err) });
      setModelError(msg);
      toast.error(msg);
    } finally {
      setClearingKey(false);
    }
  };

  return {
    model,
    setModel,
    baseUrl,
    setBaseUrl,
    apiKey,
    setApiKey,
    hasApiKey,
    apiKeyMasked,
    maxInputTokens,
    setMaxInputTokens,
    savingModel,
    clearingKey,
    modelError,
    setModelError,
    loadRevision,
    applyModelView,
    handleSaveModel,
    handleClearApiKey,
  };
};

type ToolPathOutcomeArgs = {
  updated: SettingsView;
  pluginId: string;
  hasOverride: boolean;
  successMsg: string;
  ts: SettingsTranslator;
  setToolsError: (msg: string | null) => void;
};

const reportToolPathOutcome = ({
  updated,
  pluginId,
  hasOverride,
  successMsg,
  ts,
  setToolsError,
}: ToolPathOutcomeArgs) => {
  const probed = updated.tools.find((t) => t.plugin_id === pluginId);
  if (hasOverride && probed && probed.status === "missing") {
    const msg =
      probed.detail || ts("tools.pathNotDetected", { tool: pluginId });
    setToolsError(msg);
    toast.warning(msg);
    return;
  }
  toast.success(successMsg);
};

const INITIAL_INSTALL_PROGRESS: ToolInstallProgress = {
  phase: "downloading",
  downloaded_bytes: 0,
  total_bytes: null,
  percent: null,
};

const useToolsSection = (deploymentUrl: string, ts: SettingsTranslator) => {
  const [tools, setTools] = useState<PluginProbeStatus[]>([]);
  const [savedLocations, setSavedLocations] = useState<Record<string, string>>(
    {}
  );
  const [draftLocations, setDraftLocations] = useState<Record<string, string>>(
    {}
  );
  const [refreshingTools, setRefreshingTools] = useState(false);
  const [savingPluginId, setSavingPluginId] = useState<string | null>(null);
  const [installingPluginId, setInstallingPluginId] = useState<string | null>(
    null
  );
  const [installProgress, setInstallProgress] =
    useState<ToolInstallProgress | null>(null);
  const [deletingPluginId, setDeletingPluginId] = useState<string | null>(null);
  const [toolsError, setToolsError] = useState<string | null>(null);

  const applyToolsView = useCallback((view: SettingsView) => {
    setSavedLocations(view.tool_locations);
    setDraftLocations(view.tool_locations);
    setTools(view.tools);
  }, []);

  const handleDraftPathChange = (pluginId: string, value: string) => {
    setDraftLocations((prev) => ({ ...prev, [pluginId]: value }));
  };

  const persistToolLocations = async (
    pluginId: string,
    nextLocations: Record<string, string>,
    successMsg: string
  ) => {
    if (!deploymentUrl) return;
    setSavingPluginId(pluginId);
    setToolsError(null);
    try {
      const cleaned = cleanLocations(nextLocations);
      const updated = await updateSettings(deploymentUrl, { tool_locations: cleaned });
      applyToolsView(updated);
      reportToolPathOutcome({ updated, pluginId, hasOverride: Boolean(cleaned[pluginId]), successMsg, ts, setToolsError });
    } catch (err) {
      const msg = ts("tools.pathSaveFailed", { error: formatError(err) });
      setToolsError(msg);
      toast.error(msg);
    } finally {
      setSavingPluginId(null);
    }
  };

  const handleSaveToolPath = (pluginId: string, path: string) => {
    void persistToolLocations(
      pluginId,
      { ...savedLocations, [pluginId]: path.trim() },
      ts("tools.pathSaved", { tool: pluginId })
    );
  };

  const handleClearToolPath = (pluginId: string) => {
    void persistToolLocations(
      pluginId,
      omitKey(savedLocations, pluginId),
      ts("tools.pathCleared", { tool: pluginId })
    );
  };

  const handleRefreshTools = async () => {
    if (!deploymentUrl) return;
    setRefreshingTools(true);
    setToolsError(null);
    try {
      setTools(await refreshTools(deploymentUrl));
      toast.success(ts("tools.refreshed"));
    } catch (err) {
      const msg = ts("tools.refreshFailed", { error: formatError(err) });
      setToolsError(msg);
      toast.error(msg);
    } finally {
      setRefreshingTools(false);
    }
  };

  const handleDeleteUserPlugin = async (pluginId: string) => {
    if (!deploymentUrl) return;
    setDeletingPluginId(pluginId);
    setToolsError(null);
    try {
      await deleteUserPlugin(deploymentUrl, pluginId);
      setTools(await refreshTools(deploymentUrl));
      setSavedLocations((prev) => omitKey(prev, pluginId));
      setDraftLocations((prev) => omitKey(prev, pluginId));
      toast.success(ts("tools.deleted", { id: pluginId }));
    } catch (err) {
      const msg = ts("tools.deleteFailed", { error: formatError(err) });
      setToolsError(msg);
      toast.error(msg);
    } finally {
      setDeletingPluginId(null);
    }
  };

  const handleInstallTool = async (pluginId: string) => {
    if (!deploymentUrl) return;
    setInstallingPluginId(pluginId);
    setInstallProgress(INITIAL_INSTALL_PROGRESS);
    setToolsError(null);
    try {
      setTools(await installTool(deploymentUrl, pluginId, setInstallProgress));
      toast.success(ts("tools.installed", { tool: pluginId }));
    } catch (err) {
      const msg = ts("tools.installFailed", { tool: pluginId, error: formatError(err) });
      setToolsError(msg);
      toast.error(msg);
    } finally {
      setInstallingPluginId(null);
      setInstallProgress(null);
    }
  };

  return {
    tools,
    savedLocations,
    draftLocations,
    refreshingTools,
    savingPluginId,
    installingPluginId,
    installProgress,
    deletingPluginId,
    toolsError,
    setToolsError,
    applyToolsView,
    handleDraftPathChange,
    handleSaveToolPath,
    handleClearToolPath,
    handleRefreshTools,
    handleInstallTool,
    handleDeleteUserPlugin,
  };
};

export const useSettingsSections = (open: boolean, deploymentUrl: string) => {
  const { ts } = useSettingsMessages();
  const [loading, setLoading] = useState(false);
  const [loadError, setLoadError] = useState<string | null>(null);
  const modelSection = useModelSection(deploymentUrl, ts);
  const toolsSection = useToolsSection(deploymentUrl, ts);

  const { applyModelView, setModelError } = modelSection;
  const { applyToolsView, setToolsError } = toolsSection;
  const tsRef = useRef(ts);
  tsRef.current = ts;

  // Load settings eagerly on modal open without refetching when locale changes.
  useEffect(() => {
    if (!open || !deploymentUrl) return;
    let active = true;
    setLoading(true);
    setLoadError(null);
    setModelError(null);
    setToolsError(null);
    void fetchSettings(deploymentUrl)
      .then((view) => {
        if (!active) return;
        applyModelView(view);
        applyToolsView(view);
      })
      .catch((err: unknown) => {
        if (active) {
          setLoadError(
            tsRef.current("shell.loadFailed", { error: formatError(err) })
          );
        }
      })
      .finally(() => {
        if (active) setLoading(false);
      });
    return () => {
      active = false;
    };
  }, [
    open,
    deploymentUrl,
    applyModelView,
    applyToolsView,
    setModelError,
    setToolsError,
  ]);

  return {
    loading,
    loadError,
    ...modelSection,
    ...toolsSection,
  };
};
