"use client";

import React from "react";
import {
  AlertTriangle,
  Check,
  Download,
  ExternalLink,
  FolderOpen,
  Loader2,
  Trash2,
  X,
} from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import type {
  SettingsMessageKey,
  SettingsTranslator,
} from "@/msryzen/i18n/settings-messages";
import { isSafeHttpUrl } from "@/msryzen/lib/web-preview";
import type {
  PluginInstalledVia,
  PluginProbeStatus,
  ToolInstallProgress,
} from "@/msryzen/types";
import { StatusPill } from "./SettingsPrimitives";

const SOURCE_LABEL_KEYS: Record<PluginInstalledVia, SettingsMessageKey> = {
  user_location: "tools.source.user_location",
  config_location: "tools.source.config_location",
  managed: "tools.source.managed",
  path: "tools.source.path",
  missing: "tools.source.missing",
};

const isBuiltInManagedTool = (
  tool: PluginProbeStatus,
  savedOverride: string
): boolean =>
  tool.status === "ready" &&
  tool.installed_via === "managed" &&
  !tool.location &&
  !savedOverride &&
  !tool.is_user_plugin;

const formatBytes = (bytes: number): string => {
  if (bytes >= 1024 * 1024) return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
  if (bytes >= 1024) return `${Math.round(bytes / 1024)} KB`;
  return `${bytes} B`;
};

const formatProgressLabel = (
  progress: ToolInstallProgress,
  ts: SettingsTranslator
): string => {
  if (progress.phase === "verifying") return ts("tools.progress.verifying");
  if (progress.phase === "extracting") return ts("tools.progress.extracting");
  if (progress.percent !== null && progress.total_bytes) {
    const pct = `${Math.round(progress.percent)}% (${formatBytes(progress.downloaded_bytes)} / ${formatBytes(progress.total_bytes)})`;
    return ts("tools.progress.downloading", { pct });
  }
  return ts("tools.progress.downloadingUnknown", {
    loaded: formatBytes(progress.downloaded_bytes),
  });
};

export type ToolInstallProgressBarProps = {
  pluginId: string;
  progress: ToolInstallProgress;
  ts: SettingsTranslator;
};

export function ToolInstallProgressBar(props: ToolInstallProgressBarProps) {
  const { pluginId, progress, ts } = props;
  const pct =
    progress.phase === "verifying" || progress.phase === "extracting"
      ? 100
      : progress.percent;
  const label = formatProgressLabel(progress, ts);

  return (
    <div
      data-testid={`tool-progress-${pluginId}`}
      className="mt-1.5 w-full max-w-[240px]"
    >
      <div className="mb-1 flex items-center justify-between gap-2 text-[11px] text-fg-muted">
        <span className="truncate">{label}</span>
      </div>
      <div
        role="progressbar"
        aria-valuemin={0}
        aria-valuemax={100}
        aria-valuenow={pct === null ? undefined : Math.round(pct)}
        className="h-1.5 w-full overflow-hidden rounded-full bg-muted"
      >
        <div
          className="h-full rounded-full bg-primary transition-[width] duration-150"
          style={{ width: `${pct === null ? 35 : Math.max(4, pct)}%` }}
        />
      </div>
    </div>
  );
}

type ToolVersionMetaProps = {
  tool: PluginProbeStatus;
  ts: SettingsTranslator;
};

function ToolVersionMeta({ tool, ts }: ToolVersionMetaProps) {
  if (tool.status !== "ready" || !tool.detected_version) return null;
  if (tool.version_status === "mismatch") {
    return (
      <div
        data-testid={`tool-version-warning-${tool.plugin_id}`}
        className="mt-1.5 flex items-start gap-1 text-[11px] text-amber-600 dark:text-amber-400"
      >
        <AlertTriangle className="mt-0.5 h-3 w-3 shrink-0" aria-hidden />
        <span>
          {ts("tools.version.mismatch", {
            detected: tool.detected_version,
            expected: tool.version,
          })}
        </span>
      </div>
    );
  }
  return (
    <div
      data-testid={`tool-version-ok-${tool.plugin_id}`}
      className="mt-1 font-mono text-[11px] text-fg-subtle"
    >
      {ts("tools.version.match", { version: tool.detected_version })}
    </div>
  );
}

type ToolPathActionsProps = {
  pluginId: string;
  isUserPlugin: boolean;
  savedOverride: string;
  canSave: boolean;
  savingThis: boolean;
  busyAny: boolean;
  ts: SettingsTranslator;
  onPickFolder: () => void;
  onSavePath: () => void;
  onClearLocation: () => void;
  onRequestDelete: () => void;
};

function ToolPathActions(props: ToolPathActionsProps) {
  const {
    pluginId,
    isUserPlugin,
    savedOverride,
    canSave,
    savingThis,
    busyAny,
    ts,
    onPickFolder,
    onSavePath,
    onClearLocation,
    onRequestDelete,
  } = props;

  return (
    <>
      <Button
        type="button"
        variant="outline"
        size="sm"
        disabled={busyAny}
        onClick={onPickFolder}
        className="h-8 shrink-0 px-2.5 text-xs"
      >
        <FolderOpen className="h-3.5 w-3.5" aria-hidden />
        <span>{ts("tools.browse")}</span>
      </Button>
      <Button
        type="button"
        variant={canSave ? "default" : "outline"}
        size="sm"
        disabled={!canSave}
        data-testid={`tool-save-${pluginId}`}
        onClick={onSavePath}
        className="h-8 shrink-0 px-2.5 text-xs"
      >
        {savingThis ? (
          <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden />
        ) : (
          <Check className="h-3.5 w-3.5" aria-hidden />
        )}
        <span>{savingThis ? ts("tools.savingPath") : ts("tools.savePath")}</span>
      </Button>
      {savedOverride && (
        <Button
          type="button"
          variant="ghost"
          size="icon"
          disabled={busyAny}
          aria-label={ts("tools.clearPath")}
          title={ts("tools.clearPath")}
          onClick={onClearLocation}
          className="h-8 w-8 shrink-0 text-fg-muted hover:text-foreground"
        >
          <X className="h-3.5 w-3.5" aria-hidden />
        </Button>
      )}
      {isUserPlugin && (
        <Button
          type="button"
          variant="ghost"
          size="icon"
          disabled={busyAny}
          data-testid={`tool-delete-${pluginId}`}
          aria-label={ts("tools.delete")}
          title={ts("tools.delete")}
          onClick={onRequestDelete}
          className="h-8 w-8 shrink-0 text-destructive hover:text-destructive"
        >
          <Trash2 className="h-3.5 w-3.5" aria-hidden />
        </Button>
      )}
    </>
  );
}

type ToolMissingActionsProps = {
  pluginId: string;
  installable: boolean;
  downloadUrl: string | null;
  installingThis: boolean;
  busyAny: boolean;
  ts: SettingsTranslator;
  onInstall: () => void;
};

function ToolMissingActions(props: ToolMissingActionsProps) {
  const {
    pluginId,
    installable,
    downloadUrl,
    installingThis,
    busyAny,
    ts,
    onInstall,
  } = props;
  if (!installable && !downloadUrl) return null;

  return (
    <div className="mt-1.5 flex flex-wrap items-center gap-1.5">
      {installable && (
        <Button
          type="button"
          variant="default"
          size="sm"
          disabled={busyAny}
          data-testid={`tool-install-${pluginId}`}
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
      {downloadUrl && (
        <a
          href={downloadUrl}
          target="_blank"
          rel="noopener noreferrer"
          data-testid={`tool-download-${pluginId}`}
          title={downloadUrl}
          className="inline-flex h-6 items-center gap-1 rounded-md border border-line bg-background px-2 text-[11px] font-medium text-fg-muted transition-colors hover:bg-hover hover:text-foreground"
        >
          <span>{ts("tools.downloadLink")}</span>
          <ExternalLink className="h-3 w-3" aria-hidden />
        </a>
      )}
    </div>
  );
}

type ToolStatusCellProps = {
  tool: PluginProbeStatus;
  installingThis: boolean;
  installProgress: ToolInstallProgress | null;
  busyAny: boolean;
  ts: SettingsTranslator;
  onInstall: () => void;
};

function ToolStatusCell(props: ToolStatusCellProps) {
  const { tool, installingThis, installProgress, busyAny, ts, onInstall } =
    props;
  const isReady = tool.status === "ready";
  const safeDownloadUrl =
    tool.download_url && isSafeHttpUrl(tool.download_url)
      ? tool.download_url
      : null;

  return (
    <td className="border-b border-line px-3 py-3 align-top">
      <div className="flex flex-wrap items-center gap-1.5">
        <StatusPill
          status={tool.status}
          tone={isReady ? "ok" : "error"}
          label={ts(isReady ? "tools.status.ready" : "tools.status.missing")}
        />
        <span className="rounded border border-line bg-surface-2 px-1.5 py-0.5 text-[11px] text-fg-muted whitespace-nowrap">
          {ts(SOURCE_LABEL_KEYS[tool.installed_via])}
        </span>
      </div>
      <ToolVersionMeta tool={tool} ts={ts} />
      {!isReady && tool.detail && (
        <div
          className="mt-1.5 max-w-[220px] truncate text-xs text-danger"
          title={tool.detail}
          data-testid={`tool-diagnostic-${tool.plugin_id}`}
        >
          {tool.detail}
        </div>
      )}
      {!isReady && (
        <ToolMissingActions
          pluginId={tool.plugin_id}
          installable={Boolean(tool.installable)}
          downloadUrl={safeDownloadUrl}
          installingThis={installingThis}
          busyAny={busyAny}
          ts={ts}
          onInstall={onInstall}
        />
      )}
      {installingThis && installProgress && (
        <ToolInstallProgressBar
          pluginId={tool.plugin_id}
          progress={installProgress}
          ts={ts}
        />
      )}
    </td>
  );
}

export type ToolLocationRowProps = {
  tool: PluginProbeStatus;
  savedOverride: string;
  draftValue: string;
  savingThis: boolean;
  installingThis: boolean;
  installProgress: ToolInstallProgress | null;
  busyAny: boolean;
  ts: SettingsTranslator;
  onDraftChange: (value: string) => void;
  onPickFolder: () => void;
  onSavePath: () => void;
  onInstall: () => void;
  onClearLocation: () => void;
  onRequestDelete: () => void;
};

export function ToolLocationRow(props: ToolLocationRowProps) {
  const {
    tool,
    savedOverride,
    draftValue,
    savingThis,
    installingThis,
    installProgress,
    busyAny,
    ts,
    onDraftChange,
    onPickFolder,
    onSavePath,
    onInstall,
    onClearLocation,
    onRequestDelete,
  } = props;
  const isBuiltInManaged = isBuiltInManagedTool(tool, savedOverride);
  const baseline = savedOverride || tool.location || "";
  const canSave =
    draftValue.trim() !== baseline.trim() &&
    draftValue.trim().length > 0 &&
    !busyAny;

  return (
    <tr
      data-testid={`tool-row-${tool.plugin_id}`}
      className="transition-colors hover:bg-hover/60"
    >
      <td className="border-b border-line px-3 py-3 align-top whitespace-nowrap">
        <div className="flex items-center gap-1.5">
          <span className="text-[13px] font-medium text-foreground">
            {tool.plugin_id}
          </span>
          {tool.is_user_plugin && (
            <span className="rounded bg-secondary px-1.5 py-0.5 text-[11px] font-medium text-secondary-foreground">
              {ts("tools.badge.custom")}
            </span>
          )}
        </div>
        {tool.version && (
          <div className="mt-0.5 font-mono text-xs text-fg-subtle">
            {tool.version}
          </div>
        )}
      </td>

      <ToolStatusCell
        tool={tool}
        installingThis={installingThis}
        installProgress={installProgress}
        busyAny={busyAny}
        ts={ts}
        onInstall={onInstall}
      />

      <td className="border-b border-line px-3 py-3 align-top">
        {isBuiltInManaged ? (
          <div className="flex h-8 items-center text-xs text-fg-subtle">
            {ts("tools.builtInNoPath")}
          </div>
        ) : (
          <div className="flex items-center gap-1.5">
            <Input
              value={draftValue}
              disabled={busyAny}
              aria-label={ts("tools.pathAria", { tool: tool.plugin_id })}
              placeholder={ts("tools.pathPlaceholder")}
              title={draftValue || tool.detail || ""}
              onChange={(event) => onDraftChange(event.target.value)}
              onKeyDown={(event) => {
                if (event.key === "Enter" && canSave) {
                  event.preventDefault();
                  onSavePath();
                }
              }}
              className="h-8 min-w-[200px] flex-1 font-mono text-xs shadow-none"
            />
            <ToolPathActions
              pluginId={tool.plugin_id}
              isUserPlugin={Boolean(tool.is_user_plugin)}
              savedOverride={savedOverride}
              canSave={canSave}
              savingThis={savingThis}
              busyAny={busyAny}
              ts={ts}
              onPickFolder={onPickFolder}
              onSavePath={onSavePath}
              onClearLocation={onClearLocation}
              onRequestDelete={onRequestDelete}
            />
          </div>
        )}
      </td>
    </tr>
  );
}
