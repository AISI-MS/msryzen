"use client";

import React, { useMemo, useState } from "react";
import { RefreshCw, Search } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { cn } from "@/lib/utils";
import {
  type SettingsMessageKey,
  type SettingsTranslator,
  useSettingsMessages,
} from "@/msryzen/i18n/settings-messages";
import type { PluginProbeStatus, ToolInstallProgress } from "@/msryzen/types";
import {
  ConfirmModal,
  EmptyState,
  SettingsPageFrame,
} from "./SettingsPrimitives";
import { ToolLocationRow } from "./ToolLocationRow";

type ToolStatusFilter = "all" | "ready" | "missing" | "custom";

const STATUS_FILTERS: ReadonlyArray<{
  id: ToolStatusFilter;
  labelKey: SettingsMessageKey;
}> = [
  { id: "all", labelKey: "tools.filter.all" },
  { id: "ready", labelKey: "tools.filter.ready" },
  { id: "missing", labelKey: "tools.filter.missing" },
  { id: "custom", labelKey: "tools.filter.custom" },
];

const matchesFilter = (
  tool: PluginProbeStatus,
  filter: ToolStatusFilter
): boolean => {
  if (filter === "ready") return tool.status === "ready";
  if (filter === "missing") return tool.status === "missing";
  if (filter === "custom") return Boolean(tool.is_user_plugin);
  return true;
};

const matchesQuery = (
  tool: PluginProbeStatus,
  draftPath: string,
  query: string
): boolean => {
  if (!query) return true;
  const haystacks = [
    tool.plugin_id,
    tool.version,
    tool.detected_version ?? "",
    tool.location ?? "",
    draftPath,
    tool.detail ?? "",
    tool.installed_via,
  ];
  return haystacks.some((field) => field.toLowerCase().includes(query));
};

export type ToolLocationsTabProps = {
  tools: PluginProbeStatus[];
  savedLocations: Record<string, string>;
  draftLocations: Record<string, string>;
  refreshing: boolean;
  savingPluginId: string | null;
  installingPluginId: string | null;
  installProgress: ToolInstallProgress | null;
  deletingPluginId: string | null;
  errorMessage: string | null;
  portalContainer: HTMLElement | null;
  onRefresh: () => void;
  onInstallTool: (pluginId: string) => void;
  onDraftChange: (pluginId: string, value: string) => void;
  onPickFolder: (pluginId: string) => void;
  onSavePath: (pluginId: string, path: string) => void;
  onClearLocation: (pluginId: string) => void;
  onDeleteUserPlugin: (pluginId: string) => void;
};

type ToolsToolbarProps = {
  total: number;
  readyCount: number;
  missingCount: number;
  query: string;
  filter: ToolStatusFilter;
  refreshing: boolean;
  ts: SettingsTranslator;
  onQueryChange: (value: string) => void;
  onFilterChange: (next: ToolStatusFilter) => void;
  onRefresh: () => void;
};

function ToolsToolbar(props: ToolsToolbarProps) {
  const {
    total,
    readyCount,
    missingCount,
    query,
    filter,
    refreshing,
    ts,
    onQueryChange,
    onFilterChange,
    onRefresh,
  } = props;

  return (
    <div className="flex flex-wrap items-center gap-x-3 gap-y-2">
      <div
        data-testid="settings-tools-counts"
        className="text-[13px] text-fg-muted whitespace-nowrap tabular-nums"
      >
        {ts("tools.counts", {
          total,
          ready: readyCount,
          missing: missingCount,
        })}
      </div>

      <div className="relative w-56 max-w-full">
        <Search
          className="pointer-events-none absolute left-2.5 top-2 h-4 w-4 text-fg-subtle"
          aria-hidden
        />
        <Input
          value={query}
          aria-label={ts("tools.searchAria")}
          data-testid="settings-tools-search"
          placeholder={ts("tools.searchPlaceholder")}
          onChange={(event) => onQueryChange(event.target.value)}
          className="h-8 bg-background pl-8 text-xs shadow-none"
        />
      </div>

      <div
        role="group"
        aria-label={ts("tools.filterAria")}
        className="inline-flex flex-wrap rounded-lg bg-muted p-0.5"
      >
        {STATUS_FILTERS.map((item) => {
          const active = filter === item.id;
          return (
            <button
              key={item.id}
              type="button"
              aria-pressed={active}
              data-testid={`tools-filter-${item.id}`}
              onClick={() => onFilterChange(item.id)}
              className={cn(
                "rounded-md px-2.5 py-1 text-xs whitespace-nowrap transition-colors",
                active
                  ? "bg-card font-medium text-foreground ring-1 ring-line"
                  : "text-fg-muted hover:text-foreground"
              )}
            >
              {ts(item.labelKey)}
            </button>
          );
        })}
      </div>

      <span className="flex-1" />

      <Button
        type="button"
        variant="outline"
        size="sm"
        disabled={refreshing}
        data-testid="settings-tools-refresh"
        onClick={onRefresh}
        className="h-8 text-xs"
      >
        <RefreshCw
          className={cn("h-3.5 w-3.5", refreshing && "animate-spin")}
          aria-hidden
        />
        <span>{refreshing ? ts("tools.refreshing") : ts("tools.refresh")}</span>
      </Button>
    </div>
  );
}

type ToolsTableProps = {
  visibleTools: PluginProbeStatus[];
  savedLocations: Record<string, string>;
  draftLocations: Record<string, string>;
  savingPluginId: string | null;
  installingPluginId: string | null;
  installProgress: ToolInstallProgress | null;
  busyAny: boolean;
  ts: SettingsTranslator;
  onDraftChange: (pluginId: string, value: string) => void;
  onPickFolder: (pluginId: string) => void;
  onSavePath: (pluginId: string, path: string) => void;
  onInstallTool: (pluginId: string) => void;
  onClearLocation: (pluginId: string) => void;
  onRequestDelete: (pluginId: string) => void;
};

function ToolsTable(props: ToolsTableProps) {
  const {
    visibleTools,
    savedLocations,
    draftLocations,
    savingPluginId,
    installingPluginId,
    installProgress,
    busyAny,
    ts,
    onDraftChange,
    onPickFolder,
    onSavePath,
    onInstallTool,
    onClearLocation,
    onRequestDelete,
  } = props;

  return (
    <table className="w-full min-w-[660px] border-separate border-spacing-0 text-left text-xs">
      <thead>
        <tr>
          <th
            scope="col"
            className="sticky top-0 z-10 border-b border-line bg-surface-2 px-3 py-2 text-xs font-medium whitespace-nowrap text-fg-muted"
          >
            {ts("tools.column.tool")}
          </th>
          <th
            scope="col"
            className="sticky top-0 z-10 border-b border-line bg-surface-2 px-3 py-2 text-xs font-medium whitespace-nowrap text-fg-muted"
          >
            {ts("tools.column.status")}
          </th>
          <th
            scope="col"
            className="sticky top-0 z-10 border-b border-line bg-surface-2 px-3 py-2 text-xs font-medium whitespace-nowrap text-fg-muted"
          >
            {ts("tools.column.path")}
          </th>
        </tr>
      </thead>
      <tbody>
        {visibleTools.map((tool) => {
          const savedOverride = savedLocations[tool.plugin_id] ?? "";
          const resolvedDraft =
            tool.plugin_id in draftLocations
              ? draftLocations[tool.plugin_id]
              : savedOverride || tool.location || "";
          return (
            <ToolLocationRow
              key={tool.plugin_id}
              tool={tool}
              savedOverride={savedOverride}
              draftValue={resolvedDraft}
              savingThis={savingPluginId === tool.plugin_id}
              installingThis={installingPluginId === tool.plugin_id}
              installProgress={installProgress}
              busyAny={busyAny}
              ts={ts}
              onDraftChange={(val) => onDraftChange(tool.plugin_id, val)}
              onPickFolder={() => onPickFolder(tool.plugin_id)}
              onSavePath={() => onSavePath(tool.plugin_id, resolvedDraft)}
              onInstall={() => onInstallTool(tool.plugin_id)}
              onClearLocation={() => onClearLocation(tool.plugin_id)}
              onRequestDelete={() => onRequestDelete(tool.plugin_id)}
            />
          );
        })}
      </tbody>
    </table>
  );
}

export function ToolLocationsTab(props: ToolLocationsTabProps) {
  const {
    tools,
    savedLocations,
    draftLocations,
    refreshing,
    savingPluginId,
    installingPluginId,
    installProgress,
    deletingPluginId,
    errorMessage,
    portalContainer,
    onRefresh,
    onInstallTool,
    onDraftChange,
    onPickFolder,
    onSavePath,
    onClearLocation,
    onDeleteUserPlugin,
  } = props;
  const { ts } = useSettingsMessages();
  const [query, setQuery] = useState("");
  const [filter, setFilter] = useState<ToolStatusFilter>("all");
  const [confirmDeleteId, setConfirmDeleteId] = useState<string | null>(null);

  const readyCount = useMemo(
    () => tools.filter((item) => item.status === "ready").length,
    [tools]
  );
  const visibleTools = useMemo(() => {
    const normalized = query.trim().toLowerCase();
    return tools.filter(
      (tool) =>
        matchesFilter(tool, filter) &&
        matchesQuery(tool, draftLocations[tool.plugin_id] ?? "", normalized)
    );
  }, [tools, filter, query, draftLocations]);

  const busyAny =
    savingPluginId !== null ||
    installingPluginId !== null ||
    deletingPluginId !== null;

  return (
    <SettingsPageFrame
      title={ts("tools.title")}
      toolbar={
        <div className="flex flex-col gap-2">
          <ToolsToolbar
            total={tools.length}
            readyCount={readyCount}
            missingCount={tools.length - readyCount}
            query={query}
            filter={filter}
            refreshing={refreshing}
            ts={ts}
            onQueryChange={setQuery}
            onFilterChange={setFilter}
            onRefresh={onRefresh}
          />
          <p className="text-xs leading-relaxed text-fg-muted">
            {ts("tools.hint")}
          </p>
        </div>
      }
    >
      {errorMessage && (
        <p
          role="alert"
          className="rounded-xl border border-danger/30 bg-danger-soft px-4 py-2.5 text-xs text-danger"
        >
          {errorMessage}
        </p>
      )}

      <div className="min-h-0 flex-1 overflow-auto rounded-xl border border-line bg-card">
        {tools.length === 0 && <EmptyState>{ts("tools.empty")}</EmptyState>}
        {tools.length > 0 && visibleTools.length === 0 && (
          <EmptyState>{ts("tools.emptyFiltered")}</EmptyState>
        )}
        {tools.length > 0 && visibleTools.length > 0 && (
          <ToolsTable
            visibleTools={visibleTools}
            savedLocations={savedLocations}
            draftLocations={draftLocations}
            savingPluginId={savingPluginId}
            installingPluginId={installingPluginId}
            installProgress={installProgress}
            busyAny={busyAny}
            ts={ts}
            onDraftChange={onDraftChange}
            onPickFolder={onPickFolder}
            onSavePath={onSavePath}
            onInstallTool={onInstallTool}
            onClearLocation={onClearLocation}
            onRequestDelete={setConfirmDeleteId}
          />
        )}
      </div>

      {confirmDeleteId && (
        <ConfirmModal
          title={ts("tools.deleteTitle")}
          message={ts("tools.deleteMessage", { id: confirmDeleteId })}
          confirmLabel={
            deletingPluginId === confirmDeleteId
              ? ts("tools.deleting")
              : ts("tools.deleteConfirm")
          }
          cancelLabel={ts("common.cancel")}
          busy={deletingPluginId === confirmDeleteId}
          destructive
          container={portalContainer}
          onConfirm={() => {
            const targetId = confirmDeleteId;
            setConfirmDeleteId(null);
            onDeleteUserPlugin(targetId);
          }}
          onCancel={() => setConfirmDeleteId(null)}
        />
      )}
    </SettingsPageFrame>
  );
}
