"use client";

import { useCallback, useEffect, useState } from "react";
import { toast } from "sonner";
import {
  deleteUserPlugin,
  fetchSettings,
  refreshTools,
  updateSettings,
} from "@/msryzen/api/client";
import { useLocale } from "@/msryzen/i18n";
import type {
  PluginProbeStatus,
  SettingsUpdatePayload,
  SettingsView,
} from "@/msryzen/types";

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

const cleanToolLocations = (
  locations: Record<string, string>
): Record<string, string> => {
  const cleaned: Record<string, string> = {};
  for (const [key, value] of Object.entries(locations)) {
    const trimmed = value.trim();
    if (trimmed) cleaned[key] = trimmed;
  }
  return cleaned;
};

const omitLocationKey = (
  prev: Record<string, string>,
  pluginId: string
): Record<string, string> => {
  if (!(pluginId in prev)) return prev;
  const next = { ...prev };
  delete next[pluginId];
  return next;
};

const buildSettingsPayload = (params: {
  model: string;
  baseUrl: string;
  apiKey: string;
  maxInputTokens: number | null;
  locationsDirty: boolean;
  toolLocations: Record<string, string>;
}): SettingsUpdatePayload => {
  const payload: SettingsUpdatePayload = {
    model: params.model.trim(),
    base_url: params.baseUrl.trim() || null,
    max_input_tokens: params.maxInputTokens,
  };
  if (params.locationsDirty) {
    payload.tool_locations = cleanToolLocations(params.toolLocations);
  }
  if (params.apiKey.trim()) {
    payload.api_key = params.apiKey.trim();
  }
  return payload;
};

const formatError = (err: unknown): string =>
  err instanceof Error ? err.message : String(err);

const useLoadSettings = (params: {
  open: boolean;
  deploymentUrl: string;
  applyView: (view: SettingsView) => void;
  setLoading: (v: boolean) => void;
  setErrorMessage: (v: string | null) => void;
  t: ReturnType<typeof useLocale>["t"];
}) => {
  const { open, deploymentUrl, applyView, setLoading, setErrorMessage, t } =
    params;
  useEffect(() => {
    if (!open || !deploymentUrl) return;
    let active = true;
    setLoading(true);
    setErrorMessage(null);
    void fetchSettings(deploymentUrl)
      .then((view) => {
        if (active) applyView(view);
      })
      .catch((err: unknown) => {
        if (active) {
          setErrorMessage(t("settings.loadFailed", { error: formatError(err) }));
        }
      })
      .finally(() => {
        if (active) setLoading(false);
      });
    return () => {
      active = false;
    };
  }, [open, deploymentUrl, applyView, setLoading, setErrorMessage, t]);
};

export const useSettingsForm = (
  open: boolean,
  deploymentUrl: string,
  onSaved: () => void
) => {
  const { t } = useLocale();
  const [loading, setLoading] = useState(false);
  const [saving, setSaving] = useState(false);
  const [refreshing, setRefreshing] = useState(false);
  const [deletingPluginId, setDeletingPluginId] = useState<string | null>(null);
  const [errorMessage, setErrorMessage] = useState<string | null>(null);
  const [model, setModel] = useState("");
  const [baseUrl, setBaseUrl] = useState("");
  const [apiKey, setApiKey] = useState("");
  const [hasApiKey, setHasApiKey] = useState(false);
  const [apiKeyMasked, setApiKeyMasked] = useState<string | null>(null);
  const [maxInputTokens, setMaxInputTokens] = useState("");
  const [toolLocations, setToolLocations] = useState<Record<string, string>>(
    {}
  );
  const [locationsDirty, setLocationsDirty] = useState(false);
  const [tools, setTools] = useState<PluginProbeStatus[]>([]);

  const updateToolLocations = (
    updater:
      | Record<string, string>
      | ((prev: Record<string, string>) => Record<string, string>)
  ) => {
    setLocationsDirty(true);
    setToolLocations(updater);
  };

  const applyView = useCallback((view: SettingsView) => {
    setModel(view.model);
    setBaseUrl(view.base_url ?? "");
    setApiKey("");
    setHasApiKey(view.has_api_key);
    setApiKeyMasked(view.api_key_masked ?? null);
    setMaxInputTokens(
      view.max_input_tokens != null ? String(view.max_input_tokens) : ""
    );
    setToolLocations(view.tool_locations);
    setLocationsDirty(false);
    setTools(view.tools);
  }, []);

  useLoadSettings({
    open,
    deploymentUrl,
    applyView,
    setLoading,
    setErrorMessage,
    t,
  });

  const handleRefreshTools = async () => {
    if (!deploymentUrl) return;
    setRefreshing(true);
    setErrorMessage(null);
    try {
      const nextTools = await refreshTools(deploymentUrl);
      setTools(nextTools);
      toast.success(t("settings.tools.refreshed"));
    } catch (err) {
      const msg = err instanceof Error ? err.message : String(err);
      setErrorMessage(t("settings.tools.refreshFailed", { error: msg }));
    } finally {
      setRefreshing(false);
    }
  };

  const handleDeleteUserPlugin = async (pluginId: string) => {
    if (!deploymentUrl) return;
    setDeletingPluginId(pluginId);
    setErrorMessage(null);
    try {
      await deleteUserPlugin(deploymentUrl, pluginId);
      setTools(await refreshTools(deploymentUrl));
      setToolLocations((prev) => omitLocationKey(prev, pluginId));
      toast.success(t("settings.tools.deletedUserPlugin", { id: pluginId }));
    } catch (err) {
      const msg = err instanceof Error ? err.message : String(err);
      setErrorMessage(
        t("settings.tools.deleteUserPluginFailed", { error: msg })
      );
    } finally {
      setDeletingPluginId(null);
    }
  };

  const handleSave = async () => {
    if (!deploymentUrl) return;
    const tokensResult = parseMaxTokens(maxInputTokens);
    if (!tokensResult.valid) {
      setErrorMessage(t("settings.model.invalidMaxTokens"));
      return;
    }
    const payload = buildSettingsPayload({
      model,
      baseUrl,
      apiKey,
      maxInputTokens: tokensResult.value,
      locationsDirty,
      toolLocations,
    });
    setSaving(true);
    setErrorMessage(null);
    try {
      const updated = await updateSettings(deploymentUrl, payload);
      applyView(updated);
      toast.success(t("settings.saved"));
      onSaved();
    } catch (err) {
      const msg = err instanceof Error ? err.message : String(err);
      setErrorMessage(t("settings.saveFailed", { error: msg }));
    } finally {
      setSaving(false);
    }
  };

  return {
    loading,
    saving,
    refreshing,
    deletingPluginId,
    errorMessage,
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
    toolLocations,
    setToolLocations: updateToolLocations,
    tools,
    handleRefreshTools,
    handleDeleteUserPlugin,
    handleSave,
  };
};
