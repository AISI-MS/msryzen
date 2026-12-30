"use client";

import React, { useState } from "react";
import {
  AlertCircle,
  ChevronDown,
  ChevronRight,
  Loader2,
  Pencil,
  PlugZap,
  Trash2,
  Wrench,
} from "lucide-react";
import { Button } from "@/components/ui/button";
import { Switch } from "@/components/ui/switch";
import type { ExtensionsTranslator } from "@/msryzen/i18n/extensions-messages";
import type { McpServerView, McpToolInfo } from "@/msryzen/types";
import {
  type SettingsStatusTone,
  StatusPill,
} from "./SettingsPrimitives";

export type McpServerRowProps = {
  server: McpServerView;
  toggling: boolean;
  testing: boolean;
  deleting: boolean;
  te: ExtensionsTranslator;
  onToggleEnabled: (enabled: boolean) => void;
  onTest: () => void;
  onEdit: () => void;
  onRequestDelete: () => void;
};

const getStatusBadge = (
  server: McpServerView,
  te: ExtensionsTranslator
): { tone: SettingsStatusTone; label: string } => {
  if (server.status === "connected") {
    return {
      tone: "ok",
      label: te("mcp.status.connected", { count: server.tools.length }),
    };
  }
  if (server.status === "error") {
    return { tone: "error", label: te("mcp.status.error") };
  }
  return { tone: "off", label: te("mcp.status.disabled") };
};

const getEndpointSummary = (server: McpServerView): string => {
  if (server.transport === "http") return server.url ?? "";
  return [server.command ?? "", ...server.args].filter(Boolean).join(" ");
};

const getToolAccessBadge = (
  tool: McpToolInfo,
  te: ExtensionsTranslator
): { tone: SettingsStatusTone; label: string } => {
  if (tool.destructive_hint === true) {
    return { tone: "error", label: te("mcp.toolDestructive") };
  }
  if (tool.read_only_hint === true) {
    return { tone: "ok", label: te("mcp.toolReadOnly") };
  }
  return { tone: "warn", label: te("mcp.toolWrite") };
};

function McpToolsPanel(props: {
  tools: McpToolInfo[];
  te: ExtensionsTranslator;
}) {
  const { tools, te } = props;
  if (tools.length === 0) {
    return (
      <div className="rounded-lg border border-line bg-surface-2 px-3 py-2 text-xs text-fg-subtle">
        {te("mcp.toolsEmpty")}
      </div>
    );
  }
  return (
    <div className="divide-y divide-line rounded-lg border border-line bg-surface-2">
      {tools.map((tool) => {
        const access = getToolAccessBadge(tool, te);
        return (
          <div
            key={tool.namespaced_name}
            className="flex items-start justify-between gap-3 px-3 py-2"
          >
            <div className="min-w-0 flex-1">
              <div className="truncate font-mono text-xs font-medium text-foreground">
                {tool.name}
              </div>
              {tool.description && (
                <p className="mt-0.5 text-xs leading-relaxed text-fg-muted">
                  {tool.description}
                </p>
              )}
            </div>
            <StatusPill
              status={access.label}
              tone={access.tone}
              label={access.label}
            />
          </div>
        );
      })}
    </div>
  );
}

function McpErrorBanner(props: {
  serverName: string;
  message: string;
  te: ExtensionsTranslator;
}) {
  const { serverName, message, te } = props;
  const [expanded, setExpanded] = useState(false);

  return (
    <div
      data-testid={`mcp-error-${serverName}`}
      className="rounded-lg border border-danger/30 bg-danger-soft px-3 py-2 text-xs text-danger"
    >
      <button
        type="button"
        aria-expanded={expanded}
        onClick={() => setExpanded((prev) => !prev)}
        className="flex w-full items-center justify-between gap-2 text-left font-medium"
      >
        <span className="inline-flex min-w-0 items-center gap-1.5">
          <AlertCircle className="h-3.5 w-3.5 shrink-0" aria-hidden />
          <span className="truncate">
            {expanded ? te("mcp.errorToggleHide") : message}
          </span>
        </span>
        {expanded ? (
          <ChevronDown className="h-3.5 w-3.5 shrink-0" aria-hidden />
        ) : (
          <ChevronRight className="h-3.5 w-3.5 shrink-0" aria-hidden />
        )}
      </button>
      {expanded && (
        <p className="mt-1.5 whitespace-pre-wrap break-words font-mono text-[11px] leading-relaxed">
          {message}
        </p>
      )}
    </div>
  );
}

type ServerActionsProps = {
  server: McpServerView;
  busy: boolean;
  testing: boolean;
  toolsExpanded: boolean;
  te: ExtensionsTranslator;
  onToggleEnabled: (enabled: boolean) => void;
  onTest: () => void;
  onToggleTools: () => void;
  onEdit: () => void;
  onRequestDelete: () => void;
};

function McpServerActions(props: ServerActionsProps) {
  const {
    server,
    busy,
    testing,
    toolsExpanded,
    te,
    onToggleEnabled,
    onTest,
    onToggleTools,
    onEdit,
    onRequestDelete,
  } = props;

  return (
    <div className="flex flex-wrap items-center gap-1.5">
      <Switch
        checked={server.enabled}
        disabled={busy}
        aria-label={te("mcp.toggleAria", { name: server.name })}
        data-testid={`mcp-toggle-${server.name}`}
        onCheckedChange={onToggleEnabled}
      />
      <Button
        type="button"
        variant="outline"
        size="sm"
        disabled={busy}
        data-testid={`mcp-test-${server.name}`}
        onClick={onTest}
        className="h-8 px-2.5 text-xs"
      >
        {testing ? (
          <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden />
        ) : (
          <PlugZap className="h-3.5 w-3.5" aria-hidden />
        )}
        <span>{testing ? te("mcp.testing") : te("mcp.test")}</span>
      </Button>
      <Button
        type="button"
        variant="outline"
        size="sm"
        aria-expanded={toolsExpanded}
        data-testid={`mcp-tools-toggle-${server.name}`}
        onClick={onToggleTools}
        className="h-8 px-2.5 text-xs"
      >
        <Wrench className="h-3.5 w-3.5" aria-hidden />
        <span>{te("mcp.toolsButton", { count: server.tools.length })}</span>
        {toolsExpanded ? (
          <ChevronDown className="h-3.5 w-3.5" aria-hidden />
        ) : (
          <ChevronRight className="h-3.5 w-3.5" aria-hidden />
        )}
      </Button>
      <Button
        type="button"
        variant="ghost"
        size="icon"
        disabled={busy}
        data-testid={`mcp-edit-${server.name}`}
        aria-label={te("mcp.edit")}
        title={te("mcp.edit")}
        onClick={onEdit}
        className="h-8 w-8 text-fg-muted hover:text-foreground"
      >
        <Pencil className="h-3.5 w-3.5" aria-hidden />
      </Button>
      <Button
        type="button"
        variant="ghost"
        size="icon"
        disabled={busy}
        data-testid={`mcp-delete-${server.name}`}
        aria-label={te("mcp.delete")}
        title={te("mcp.delete")}
        onClick={onRequestDelete}
        className="h-8 w-8 text-destructive hover:text-destructive"
      >
        <Trash2 className="h-3.5 w-3.5" aria-hidden />
      </Button>
    </div>
  );
}

export function McpServerRow(props: McpServerRowProps) {
  const {
    server,
    toggling,
    testing,
    deleting,
    te,
    onToggleEnabled,
    onTest,
    onEdit,
    onRequestDelete,
  } = props;
  const [toolsExpanded, setToolsExpanded] = useState(false);

  const busy = toggling || testing || deleting;
  const statusBadge = getStatusBadge(server, te);
  const endpoint = getEndpointSummary(server);
  const transportLabel =
    server.transport === "http"
      ? te("mcp.transport.http")
      : te("mcp.transport.stdio");

  return (
    <div
      data-testid={`mcp-server-row-${server.name}`}
      className="flex flex-col gap-2.5 px-4 py-3.5"
    >
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="min-w-0 flex-1">
          <div className="flex flex-wrap items-center gap-2">
            <span className="text-[13px] font-medium text-foreground">
              {server.name}
            </span>
            <span className="rounded border border-line bg-surface-2 px-1.5 py-0.5 font-mono text-[11px] text-fg-muted">
              {transportLabel}
            </span>
            <StatusPill
              status={server.status}
              tone={statusBadge.tone}
              label={statusBadge.label}
            />
          </div>
          {endpoint && (
            <div
              className="mt-1 truncate font-mono text-xs text-fg-subtle"
              title={endpoint}
            >
              {endpoint}
            </div>
          )}
        </div>

        <McpServerActions
          server={server}
          busy={busy}
          testing={testing}
          toolsExpanded={toolsExpanded}
          te={te}
          onToggleEnabled={onToggleEnabled}
          onTest={onTest}
          onToggleTools={() => setToolsExpanded((prev) => !prev)}
          onEdit={onEdit}
          onRequestDelete={onRequestDelete}
        />
      </div>

      {server.error_message && (
        <McpErrorBanner
          serverName={server.name}
          message={server.error_message}
          te={te}
        />
      )}

      {toolsExpanded && <McpToolsPanel tools={server.tools} te={te} />}
    </div>
  );
}
