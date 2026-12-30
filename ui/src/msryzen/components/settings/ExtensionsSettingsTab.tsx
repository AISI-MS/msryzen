"use client";

import React, { useMemo, useState } from "react";
import { Loader2, Plus, RefreshCw } from "lucide-react";
import { Button } from "@/components/ui/button";
import {
  type ExtensionsTranslator,
  useExtensionsMessages,
} from "@/msryzen/i18n/extensions-messages";
import type { McpServerView, McpSummary } from "@/msryzen/types";
import { McpServerFormDialog } from "./McpServerFormDialog";
import { McpServerRow } from "./McpServerRow";
import {
  ConfirmModal,
  EmptyState,
  SettingsGroup,
  SettingsPageFrame,
} from "./SettingsPrimitives";
import { useExtensionsSection } from "./use-extensions-section";
import { UserSkillsSection } from "./UserSkillsSection";

export type ExtensionsSettingsTabProps = {
  deploymentUrl: string;
  portalContainer: HTMLElement | null;
};

type PendingSkillDelete = {
  dirName: string;
  displayName: string;
};

type McpServersBlockProps = {
  servers: McpServerView[];
  summary: McpSummary;
  refreshing: boolean;
  togglingName: string | null;
  testingName: string | null;
  deletingName: string | null;
  te: ExtensionsTranslator;
  onRefresh: () => void;
  onAdd: () => void;
  onToggle: (name: string, enabled: boolean) => void;
  onTest: (name: string) => void;
  onEdit: (server: McpServerView) => void;
  onRequestDelete: (name: string) => void;
};

function McpServersBlock(props: McpServersBlockProps) {
  const {
    servers,
    summary,
    refreshing,
    togglingName,
    testingName,
    deletingName,
    te,
    onRefresh,
    onAdd,
    onToggle,
    onTest,
    onEdit,
    onRequestDelete,
  } = props;

  return (
    <SettingsGroup title={te("mcp.groupTitle")} hint={te("mcp.groupHint")}>
      <div className="flex flex-wrap items-center justify-between gap-2 px-4 py-3">
        <span
          data-testid="mcp-summary-counts"
          className="text-[13px] text-fg-muted tabular-nums"
        >
          {te("mcp.summary", {
            total: summary.total,
            connected: summary.connected,
            tools: summary.tool_count,
          })}
        </span>
        <div className="flex items-center gap-2">
          <Button
            type="button"
            variant="outline"
            size="sm"
            disabled={refreshing}
            data-testid="refresh-mcp-button"
            onClick={onRefresh}
            className="h-8 px-2.5 text-xs"
          >
            <RefreshCw
              className={`h-3.5 w-3.5 ${refreshing ? "animate-spin" : ""}`}
              aria-hidden
            />
            <span>{refreshing ? te("mcp.refreshing") : te("mcp.refresh")}</span>
          </Button>
          <Button
            type="button"
            size="sm"
            data-testid="add-mcp-server-button"
            onClick={onAdd}
            className="h-8 px-3 text-xs"
          >
            <Plus className="h-3.5 w-3.5" aria-hidden />
            <span>{te("mcp.addButton")}</span>
          </Button>
        </div>
      </div>

      {servers.length === 0 ? (
        <EmptyState>{te("mcp.empty")}</EmptyState>
      ) : (
        servers.map((server) => (
          <McpServerRow
            key={server.name}
            server={server}
            toggling={togglingName === server.name}
            testing={testingName === server.name}
            deleting={deletingName === server.name}
            te={te}
            onToggleEnabled={(enabled) => onToggle(server.name, enabled)}
            onTest={() => onTest(server.name)}
            onEdit={() => onEdit(server)}
            onRequestDelete={() => onRequestDelete(server.name)}
          />
        ))
      )}
    </SettingsGroup>
  );
}

export function ExtensionsSettingsTab(props: ExtensionsSettingsTabProps) {
  const { deploymentUrl, portalContainer } = props;
  const { te } = useExtensionsMessages();
  const state = useExtensionsSection(deploymentUrl);

  const [formOpen, setFormOpen] = useState(false);
  const [editingServer, setEditingServer] = useState<McpServerView | null>(
    null
  );
  const [pendingDeleteServer, setPendingDeleteServer] = useState<string | null>(
    null
  );
  const [pendingDeleteSkill, setPendingDeleteSkill] =
    useState<PendingSkillDelete | null>(null);
  const existingNames = useMemo<ReadonlySet<string>>(
    () => new Set(state.servers.map((server) => server.name)),
    [state.servers]
  );

  if (state.loading) {
    return (
      <SettingsPageFrame title={te("page.title")}>
        <div className="flex flex-1 items-center justify-center gap-2 py-16 text-sm text-fg-muted">
          <Loader2 className="h-4 w-4 animate-spin" aria-hidden />
          <span>{te("page.loading")}</span>
        </div>
      </SettingsPageFrame>
    );
  }

  return (
    <SettingsPageFrame title={te("page.title")}>
      {state.loadError && (
        <p
          role="alert"
          className="rounded-xl border border-danger/30 bg-danger-soft px-4 py-2.5 text-xs text-danger"
        >
          {state.loadError}
        </p>
      )}

      <div className="flex flex-col gap-6">
        <McpServersBlock
          servers={state.servers}
          summary={state.summary}
          refreshing={state.refreshingMcp}
          togglingName={state.togglingName}
          testingName={state.testingName}
          deletingName={state.deletingServerName}
          te={te}
          onRefresh={() => {
            void state.handleRefreshMcp();
          }}
          onAdd={() => {
            setEditingServer(null);
            setFormOpen(true);
          }}
          onToggle={(name, enabled) => {
            void state.handleToggleServer(name, enabled);
          }}
          onTest={(name) => {
            void state.handleTestSavedServer(name);
          }}
          onEdit={(server) => {
            setEditingServer(server);
            setFormOpen(true);
          }}
          onRequestDelete={setPendingDeleteServer}
        />

        <UserSkillsSection
          userSkillsDir={state.userSkillsDir}
          skills={state.skills}
          refreshing={state.refreshingSkills}
          deletingSkillName={state.deletingSkillName}
          te={te}
          onRefresh={() => {
            void state.handleRefreshSkills();
          }}
          onRequestDeleteSkill={(dirName, displayName) =>
            setPendingDeleteSkill({ dirName, displayName })
          }
        />
      </div>

      {formOpen && (
        <McpServerFormDialog
          editingServer={editingServer}
          existingNames={existingNames}
          portalContainer={portalContainer}
          te={te}
          onClose={() => setFormOpen(false)}
          onTestDraft={state.handleTestDraftServer}
          onSaveSingle={state.handleSaveServer}
          onImportBatch={state.handleImportServers}
        />
      )}

      {pendingDeleteServer && (
        <ConfirmModal
          title={te("mcp.deleteTitle")}
          message={te("mcp.deleteMessage", { name: pendingDeleteServer })}
          confirmLabel={
            state.deletingServerName === pendingDeleteServer
              ? te("mcp.deleting")
              : te("mcp.deleteConfirm")
          }
          cancelLabel={te("form.cancel")}
          busy={state.deletingServerName === pendingDeleteServer}
          destructive={true}
          container={portalContainer}
          onCancel={() => setPendingDeleteServer(null)}
          onConfirm={() => {
            const target = pendingDeleteServer;
            void state.handleDeleteServer(target).finally(() => {
              setPendingDeleteServer(null);
            });
          }}
        />
      )}

      {pendingDeleteSkill && (
        <ConfirmModal
          title={te("skills.deleteTitle")}
          message={te("skills.deleteMessage", {
            name: pendingDeleteSkill.displayName,
          })}
          confirmLabel={
            state.deletingSkillName === pendingDeleteSkill.dirName
              ? te("skills.deleting")
              : te("skills.deleteConfirm")
          }
          cancelLabel={te("form.cancel")}
          busy={state.deletingSkillName === pendingDeleteSkill.dirName}
          destructive={true}
          container={portalContainer}
          onCancel={() => setPendingDeleteSkill(null)}
          onConfirm={() => {
            const target = pendingDeleteSkill;
            void state
              .handleDeleteSkill(target.dirName, target.displayName)
              .finally(() => {
                setPendingDeleteSkill(null);
              });
          }}
        />
      )}
    </SettingsPageFrame>
  );
}
