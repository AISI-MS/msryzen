"use client";

import React from "react";
import {
  AlertTriangle,
  CheckCircle2,
  Download,
  ExternalLink,
  FolderOpen,
  Loader2,
  RefreshCw,
} from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { cn } from "@/lib/utils";
import {
  inferProviderPresetId,
  PROVIDER_PRESETS,
  type ProviderPresetId,
} from "@/msryzen/components/settings/provider-presets";
import { StatusPill } from "@/msryzen/components/settings/SettingsPrimitives";
import { ToolInstallProgressBar } from "@/msryzen/components/settings/ToolLocationRow";
import type { OnboardingTranslator } from "@/msryzen/i18n/onboarding-messages";
import type { SettingsTranslator } from "@/msryzen/i18n/settings-messages";
import { isSafeHttpUrl } from "@/msryzen/lib/web-preview";
import type {
  PluginProbeStatus,
  ToolInstallProgress,
  Workspace,
} from "@/msryzen/types";

export type ModelStepProps = {
  model: string;
  baseUrl: string;
  apiKey: string;
  hasApiKey: boolean;
  saving: boolean;
  error: string | null;
  to: OnboardingTranslator;
  onBaseUrl: (val: string) => void;
  onModel: (val: string) => void;
  onApiKey: (val: string) => void;
  onPickPreset: (id: ProviderPresetId) => void;
};

export function OnboardingModelStep(props: ModelStepProps) {
  const {
    model,
    baseUrl,
    apiKey,
    hasApiKey,
    saving,
    error,
    to,
    onBaseUrl,
    onModel,
    onApiKey,
    onPickPreset,
  } = props;
  const activePreset = inferProviderPresetId(baseUrl, model);
  const ready =
    Boolean(model.trim()) && (hasApiKey || activePreset === "ollama");

  return (
    <div className="flex flex-col gap-4">
      <div>
        <h3 className="text-sm font-semibold text-foreground">
          {to("model.heading")}
        </h3>
        <p className="mt-1 text-xs text-fg-muted">{to("model.hint")}</p>
      </div>
      {ready && (
        <div
          data-testid="onboarding-model-ready"
          className="flex items-center gap-2 rounded-lg border border-success/30 bg-success-soft px-3 py-2 text-xs text-success"
        >
          <CheckCircle2 className="h-4 w-4 shrink-0" aria-hidden />
          <span>{to("model.ready", { model })}</span>
        </div>
      )}
      <div
        className="flex flex-wrap gap-1.5"
        role="group"
        aria-label={to("model.preset")}
      >
        {PROVIDER_PRESETS.map((preset) => (
          <button
            key={preset.id}
            type="button"
            disabled={saving}
            onClick={() => onPickPreset(preset.id)}
            className={cn(
              "rounded-md border px-2.5 py-1 text-xs transition-colors",
              activePreset === preset.id
                ? "border-primary bg-selected font-medium text-foreground"
                : "border-line bg-surface-2 text-fg-muted hover:text-foreground"
            )}
          >
            {preset.id}
          </button>
        ))}
      </div>
      <div className="grid gap-3">
        <div className="grid gap-1.5">
          <Label htmlFor="onb-base-url" className="text-xs">
            {to("model.baseUrl")}
          </Label>
          <Input
            id="onb-base-url"
            data-testid="onboarding-base-url"
            value={baseUrl}
            disabled={saving}
            placeholder="https://api.example.com/v1"
            onChange={(e) => onBaseUrl(e.target.value)}
            className="h-8 font-mono text-xs shadow-none"
          />
        </div>
        <div className="grid gap-1.5">
          <Label htmlFor="onb-model-id" className="text-xs">
            {to("model.modelId")}
          </Label>
          <Input
            id="onb-model-id"
            data-testid="onboarding-model-id"
            value={model}
            disabled={saving}
            placeholder="deepseek-chat / gpt-4.1"
            onChange={(e) => onModel(e.target.value)}
            className="h-8 font-mono text-xs shadow-none"
          />
        </div>
        <div className="grid gap-1.5">
          <Label htmlFor="onb-api-key" className="text-xs">
            {to("model.apiKey")}
          </Label>
          <Input
            id="onb-api-key"
            data-testid="onboarding-api-key"
            type="password"
            value={apiKey}
            disabled={saving}
            placeholder={hasApiKey ? to("model.apiKeyKeep") : "sk-..."}
            onChange={(e) => onApiKey(e.target.value)}
            className="h-8 font-mono text-xs shadow-none"
          />
        </div>
      </div>
      {error && (
        <p
          role="alert"
          className="rounded-lg border border-danger/30 bg-danger-soft px-3 py-2 text-xs text-danger"
        >
          {error}
        </p>
      )}
    </div>
  );
}

export type WorkspaceStepProps = {
  workspaces: Workspace[];
  to: OnboardingTranslator;
  onAddWorkspace: () => void;
};

export function OnboardingWorkspaceStep({
  workspaces,
  to,
  onAddWorkspace,
}: WorkspaceStepProps) {
  return (
    <div className="flex flex-col gap-4">
      <div>
        <h3 className="text-sm font-semibold text-foreground">
          {to("ws.heading")}
        </h3>
        <p className="mt-1 text-xs text-fg-muted">{to("ws.hint")}</p>
      </div>
      {workspaces.length === 0 ? (
        <div className="rounded-xl border border-dashed border-line bg-surface-2 px-4 py-6 text-center text-xs text-fg-muted">
          {to("ws.empty")}
        </div>
      ) : (
        <ul className="flex max-h-48 flex-col gap-1.5 overflow-y-auto">
          {workspaces.map((ws) => (
            <li
              key={ws.id}
              data-testid={`onboarding-ws-${ws.id}`}
              className="flex items-center justify-between gap-2 rounded-lg border border-line bg-surface-2 px-3 py-2 text-xs"
            >
              <span className="font-medium text-foreground">{ws.name}</span>
              <span className="truncate font-mono text-[11px] text-fg-muted">
                {ws.path}
              </span>
            </li>
          ))}
        </ul>
      )}
      <div>
        <Button
          type="button"
          variant="outline"
          size="sm"
          data-testid="onboarding-add-workspace"
          onClick={onAddWorkspace}
          className="h-8 text-xs"
        >
          <FolderOpen className="h-3.5 w-3.5" aria-hidden />
          <span>{to("ws.add")}</span>
        </Button>
      </div>
    </div>
  );
}

type ToolItemProps = {
  tool: PluginProbeStatus;
  installingThis: boolean;
  progress: ToolInstallProgress | null;
  busy: boolean;
  to: OnboardingTranslator;
  ts: SettingsTranslator;
  onInstall: () => void;
  onBrowse: () => void;
};

type ToolActionsProps = {
  tool: PluginProbeStatus;
  installingThis: boolean;
  busy: boolean;
  to: OnboardingTranslator;
  ts: SettingsTranslator;
  onInstall: () => void;
  onBrowse: () => void;
};

function OnboardingToolActions(props: ToolActionsProps) {
  const { tool, installingThis, busy, to, ts, onInstall, onBrowse } = props;
  const isReady = tool.status === "ready";
  const dlUrl =
    tool.download_url && isSafeHttpUrl(tool.download_url)
      ? tool.download_url
      : null;
  const isBuiltIn =
    isReady &&
    tool.installed_via === "managed" &&
    !tool.location &&
    !tool.is_user_plugin;

  return (
    <>
      {!isReady && tool.installable && (
        <Button
          type="button"
          variant="default"
          size="sm"
          disabled={busy}
          data-testid={`onboarding-install-${tool.plugin_id}`}
          onClick={onInstall}
          className="h-6 px-2 text-[11px]"
        >
          {installingThis ? (
            <Loader2 className="h-3 w-3 animate-spin" aria-hidden />
          ) : (
            <Download className="h-3 w-3" aria-hidden />
          )}
          <span>
            {installingThis ? ts("tools.installing") : ts("tools.install")}
          </span>
        </Button>
      )}
      {!isReady && dlUrl && (
        <a
          href={dlUrl}
          target="_blank"
          rel="noopener noreferrer"
          data-testid={`onboarding-download-${tool.plugin_id}`}
          className="inline-flex h-6 items-center gap-1 rounded-md border border-line bg-background px-2 text-[11px] text-fg-muted hover:text-foreground"
        >
          <span>{ts("tools.downloadLink")}</span>
          <ExternalLink className="h-3 w-3" aria-hidden />
        </a>
      )}
      {!isBuiltIn && (
        <Button
          type="button"
          variant="outline"
          size="sm"
          disabled={busy}
          data-testid={`onboarding-browse-${tool.plugin_id}`}
          onClick={onBrowse}
          className="h-6 px-2 text-[11px]"
        >
          <FolderOpen className="h-3 w-3" aria-hidden />
          <span>{to("tools.browseRegister")}</span>
        </Button>
      )}
    </>
  );
}

function OnboardingToolItem(props: ToolItemProps) {
  const { tool, installingThis, progress, busy, to, ts, onInstall, onBrowse } =
    props;
  const isReady = tool.status === "ready";
  const showMismatch =
    isReady && tool.version_status === "mismatch" && Boolean(tool.detected_version);

  return (
    <li
      data-testid={`onboarding-tool-${tool.plugin_id}`}
      className="flex flex-col gap-1.5 rounded-lg border border-line bg-surface-2 px-3 py-2 text-xs"
    >
      <div className="flex flex-wrap items-center gap-2">
        <span className="font-medium text-foreground">{tool.plugin_id}</span>
        <span className="font-mono text-[11px] text-fg-subtle">
          {tool.version}
        </span>
        <StatusPill
          status={tool.status}
          tone={isReady ? "ok" : "error"}
          label={ts(isReady ? "tools.status.ready" : "tools.status.missing")}
        />
        <span className="flex-1" />
        <OnboardingToolActions
          tool={tool}
          installingThis={installingThis}
          busy={busy}
          to={to}
          ts={ts}
          onInstall={onInstall}
          onBrowse={onBrowse}
        />
      </div>
      {showMismatch && tool.detected_version && (
        <div className="flex items-center gap-1 text-[11px] text-amber-600 dark:text-amber-400">
          <AlertTriangle className="h-3 w-3 shrink-0" aria-hidden />
          <span>
            {ts("tools.version.mismatch", {
              detected: tool.detected_version,
              expected: tool.version,
            })}
          </span>
        </div>
      )}
      {installingThis && progress && (
        <ToolInstallProgressBar
          pluginId={tool.plugin_id}
          progress={progress}
          ts={ts}
        />
      )}
    </li>
  );
}

export type ToolsStepProps = {
  tools: PluginProbeStatus[];
  refreshing: boolean;
  installingId: string | null;
  progress: ToolInstallProgress | null;
  error: string | null;
  to: OnboardingTranslator;
  ts: SettingsTranslator;
  onRefresh: () => void;
  onInstall: (id: string) => void;
  onBrowse: (id: string) => void;
};

export function OnboardingToolsStep(props: ToolsStepProps) {
  const {
    tools,
    refreshing,
    installingId,
    progress,
    error,
    to,
    ts,
    onRefresh,
    onInstall,
    onBrowse,
  } = props;
  const ready = tools.filter((t) => t.status === "ready").length;
  const busy = refreshing || installingId !== null;

  return (
    <div className="flex min-h-0 flex-1 flex-col gap-3">
      <div className="flex items-start justify-between gap-2">
        <div>
          <h3 className="text-sm font-semibold text-foreground">
            {to("tools.heading")}
          </h3>
          <p className="mt-1 text-xs text-fg-muted">{to("tools.hint")}</p>
        </div>
        <Button
          type="button"
          variant="outline"
          size="sm"
          disabled={busy}
          onClick={onRefresh}
          className="h-7 shrink-0 text-xs"
        >
          <RefreshCw
            className={cn("h-3 w-3", refreshing && "animate-spin")}
            aria-hidden
          />
          <span>{to("tools.refresh")}</span>
        </Button>
      </div>
      <div className="text-xs text-fg-muted tabular-nums">
        {to("tools.summary", {
          ready,
          total: tools.length,
          missing: tools.length - ready,
        })}
      </div>
      {error && (
        <p
          role="alert"
          className="rounded-lg border border-danger/30 bg-danger-soft px-3 py-2 text-xs text-danger"
        >
          {error}
        </p>
      )}
      <ul className="flex max-h-64 flex-col gap-2 overflow-y-auto pr-0.5">
        {tools.map((tool) => (
          <OnboardingToolItem
            key={tool.plugin_id}
            tool={tool}
            installingThis={installingId === tool.plugin_id}
            progress={progress}
            busy={busy}
            to={to}
            ts={ts}
            onInstall={() => onInstall(tool.plugin_id)}
            onBrowse={() => onBrowse(tool.plugin_id)}
          />
        ))}
      </ul>
    </div>
  );
}
