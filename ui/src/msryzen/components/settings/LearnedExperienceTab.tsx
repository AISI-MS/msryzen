"use client";

import React, { useCallback, useEffect, useState } from "react";
import { Loader2, RefreshCw, RotateCcw, Trash2 } from "lucide-react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import {
  deleteSearchExperience,
  fetchSearchLibrary,
  restoreSearchExperience,
} from "@/msryzen/api/client";
import {
  type StudyTranslator,
  useStudyMessages,
} from "@/msryzen/i18n/study-messages";
import { formatParamPriorSummaries } from "@/msryzen/lib/study-view-helpers";
import type {
  RetiredExperienceEntry,
  SearchExperienceEntry,
  SearchLibraryOverview,
} from "@/msryzen/types";
import {
  ConfirmModal,
  EmptyState,
  SettingsGroup,
  SettingsPageFrame,
  type SettingsStatusTone,
  StatusPill,
} from "./SettingsPrimitives";

export type LearnedExperienceTabProps = {
  deploymentUrl: string;
  portalContainer: HTMLElement | null;
};

const describeReliability = (
  entry: SearchExperienceEntry,
  tStudy: StudyTranslator
): { label: string; tone: SettingsStatusTone; status: string } => {
  if (entry.uses >= 3 && entry.q_value >= 0.65) {
    return {
      status: "high",
      tone: "ok",
      label: tStudy("exp.reliability.high", { uses: entry.uses }),
    };
  }
  if (entry.uses >= 1) {
    return {
      status: "verified",
      tone: "ok",
      label: tStudy("exp.reliability.verified", { uses: entry.uses }),
    };
  }
  return {
    status: "new",
    tone: "off",
    label: tStudy("exp.reliability.new"),
  };
};

const formatRetiredDisplay = (
  entry: RetiredExperienceEntry
): { tools: string[]; summary: string } => {
  if (entry.content.trim()) {
    return { tools: entry.scope_tools, summary: entry.content.trim() };
  }
  const parts = entry.signature
    .split("|")
    .map((part) => part.trim())
    .filter(Boolean);
  let tools: string[] = [];
  if (entry.scope_tools.length > 0) {
    tools = entry.scope_tools;
  } else if (parts.length > 1) {
    tools = [parts[0]];
  }
  const rawSummary = parts.length > 1 ? parts.slice(1).join(" · ") : entry.signature;
  const summary = rawSummary.replace(/[-_]+/g, " ").trim();
  return { tools, summary };
};

function ToolChips(props: {
  tools: readonly string[];
  fallbackLabel: string;
}) {
  const { tools, fallbackLabel } = props;
  if (tools.length === 0) {
    return (
      <span className="rounded-md bg-muted px-1.5 py-0.5 text-[11px] text-fg-muted">
        {fallbackLabel}
      </span>
    );
  }
  return (
    <>
      {tools.map((tool) => (
        <span
          key={tool}
          className="rounded-md bg-muted px-1.5 py-0.5 font-mono text-[11px] text-foreground"
        >
          {tool}
        </span>
      ))}
    </>
  );
}

function ParamPriorChip(props: {
  entryId: string;
  priors: SearchExperienceEntry["param_priors"];
  tStudy: StudyTranslator;
}) {
  const { entryId, priors, tStudy } = props;
  const items = formatParamPriorSummaries(priors, tStudy);
  if (items.length === 0) return null;
  const visible = items.slice(0, 3);
  const extraCount = items.length - visible.length;
  const summary =
    extraCount > 0
      ? `${visible.join(" · ")} +${extraCount}`
      : visible.join(" · ");

  return (
    <div className="mt-1.5 flex flex-wrap items-center gap-1">
      <span
        data-testid={`experience-priors-${entryId}`}
        title={items.join(" · ")}
        className="inline-flex max-w-full items-center rounded-md border border-line/70 bg-muted/60 px-1.5 py-0.5 text-[11px] text-fg-muted"
      >
        <span className="truncate">{summary}</span>
      </span>
    </div>
  );
}

function ActiveExperienceRow(props: {
  entry: SearchExperienceEntry;
  deleting: boolean;
  tStudy: StudyTranslator;
  onRequestDelete: () => void;
}) {
  const { entry, deleting, tStudy, onRequestDelete } = props;
  const reliability = describeReliability(entry, tStudy);
  const kindLabel = tStudy(`exp.kind.${entry.kind}`);

  return (
    <div
      data-testid={`experience-active-row-${entry.id}`}
      className="flex items-start justify-between gap-3 px-4 py-3"
    >
      <div className="min-w-0 flex-1">
        <div className="flex flex-wrap items-center gap-1.5">
          <ToolChips
            tools={entry.scope_tools}
            fallbackLabel={tStudy("exp.allTools")}
          />
          <span className="rounded-full border border-line bg-surface px-2 py-0.5 text-[11px] text-fg-muted">
            {kindLabel}
          </span>
          <StatusPill
            status={reliability.status}
            tone={reliability.tone}
            label={reliability.label}
          />
        </div>
        <p className="mt-1.5 text-[13px] leading-relaxed text-foreground">
          {entry.content}
        </p>
        <ParamPriorChip
          entryId={entry.id}
          priors={entry.param_priors}
          tStudy={tStudy}
        />
      </div>

      <Button
        type="button"
        variant="ghost"
        size="icon"
        disabled={deleting}
        data-testid={`experience-delete-${entry.id}`}
        aria-label={tStudy("exp.delete")}
        title={tStudy("exp.delete")}
        onClick={onRequestDelete}
        className="h-8 w-8 shrink-0 text-destructive hover:text-destructive"
      >
        <Trash2 className="h-3.5 w-3.5" aria-hidden />
      </Button>
    </div>
  );
}

function PausedExperienceRow(props: {
  entry: RetiredExperienceEntry;
  restoring: boolean;
  tStudy: StudyTranslator;
  onRestore: () => void;
}) {
  const { entry, restoring, tStudy, onRestore } = props;
  const { tools, summary } = formatRetiredDisplay(entry);

  return (
    <div
      data-testid={`experience-paused-row-${entry.id}`}
      className="flex items-start justify-between gap-3 px-4 py-3"
    >
      <div className="min-w-0 flex-1">
        <div className="flex flex-wrap items-center gap-1.5">
          <ToolChips tools={tools} fallbackLabel={tStudy("exp.allTools")} />
          <StatusPill
            status="paused"
            tone="off"
            label={tStudy("exp.reliability.paused")}
          />
        </div>
        {summary && (
          <p className="mt-1.5 text-[13px] leading-relaxed text-fg-muted">
            {summary}
          </p>
        )}
      </div>

      <Button
        type="button"
        variant="outline"
        size="sm"
        disabled={restoring}
        data-testid={`experience-restore-${entry.id}`}
        onClick={onRestore}
        className="h-8 shrink-0 gap-1.5 px-2.5 text-xs"
      >
        <RotateCcw className="h-3.5 w-3.5" aria-hidden />
        <span>
          {restoring ? tStudy("exp.restoring") : tStudy("exp.restore")}
        </span>
      </Button>
    </div>
  );
}

function ExperienceListBody(props: {
  loading: boolean;
  overview: SearchLibraryOverview;
  deletingId: string | null;
  restoringId: string | null;
  tStudy: StudyTranslator;
  onRequestDelete: (entry: SearchExperienceEntry) => void;
  onRestore: (entryId: string) => void;
}) {
  const {
    loading,
    overview,
    deletingId,
    restoringId,
    tStudy,
    onRequestDelete,
    onRestore,
  } = props;

  if (loading) {
    return (
      <div className="flex flex-1 items-center justify-center gap-2 py-12 text-sm text-fg-muted">
        <Loader2 className="h-4 w-4 animate-spin" aria-hidden />
        <span>{tStudy("exp.refreshing")}</span>
      </div>
    );
  }
  if (overview.active.length === 0 && overview.graveyard.length === 0) {
    return <EmptyState>{tStudy("exp.empty")}</EmptyState>;
  }

  return (
    <div className="flex flex-col gap-5">
      {overview.active.length > 0 && (
        <SettingsGroup
          title={tStudy("exp.group.active")}
          hint={tStudy("exp.group.activeHint")}
        >
          {overview.active.map((entry) => (
            <ActiveExperienceRow
              key={entry.id}
              entry={entry}
              deleting={deletingId === entry.id}
              tStudy={tStudy}
              onRequestDelete={() => onRequestDelete(entry)}
            />
          ))}
        </SettingsGroup>
      )}

      {overview.graveyard.length > 0 && (
        <SettingsGroup
          title={tStudy("exp.group.paused")}
          hint={tStudy("exp.group.pausedHint")}
        >
          {overview.graveyard.map((entry) => (
            <PausedExperienceRow
              key={entry.id}
              entry={entry}
              restoring={restoringId === entry.id}
              tStudy={tStudy}
              onRestore={() => onRestore(entry.id)}
            />
          ))}
        </SettingsGroup>
      )}
    </div>
  );
}

type ExperienceToolbarProps = {
  loading: boolean;
  refreshing: boolean;
  tStudy: StudyTranslator;
  onRefresh: () => void;
};

function ExperienceToolbar(props: ExperienceToolbarProps) {
  const { loading, refreshing, tStudy, onRefresh } = props;
  return (
    <div className="flex flex-wrap items-center justify-between gap-2">
      <p className="text-xs leading-relaxed text-fg-muted">
        {tStudy("exp.subtitle")}
      </p>
      <Button
        type="button"
        variant="outline"
        size="sm"
        disabled={loading || refreshing}
        data-testid="experience-refresh-button"
        onClick={onRefresh}
        className="h-8 gap-1.5 text-xs"
      >
        <RefreshCw
          className={
            refreshing ? "h-3.5 w-3.5 animate-spin" : "h-3.5 w-3.5"
          }
          aria-hidden
        />
        <span>
          {refreshing ? tStudy("exp.refreshing") : tStudy("exp.refresh")}
        </span>
      </Button>
    </div>
  );
}

export function LearnedExperienceTab(props: LearnedExperienceTabProps) {
  const { deploymentUrl, portalContainer } = props;
  const { tStudy } = useStudyMessages();
  const [overview, setOverview] = useState<SearchLibraryOverview>({
    active: [],
    graveyard: [],
  });
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const [errorMessage, setErrorMessage] = useState<string | null>(null);
  const [pendingDelete, setPendingDelete] =
    useState<SearchExperienceEntry | null>(null);
  const [deletingId, setDeletingId] = useState<string | null>(null);
  const [restoringId, setRestoringId] = useState<string | null>(null);

  const loadLibrary = useCallback(
    async (silent = false) => {
      if (!deploymentUrl) {
        setLoading(false);
        return;
      }
      if (silent) setRefreshing(true);
      else setLoading(true);
      setErrorMessage(null);
      try {
        const result = await fetchSearchLibrary(deploymentUrl);
        setOverview(result);
      } catch (err) {
        const msg = err instanceof Error ? err.message : String(err);
        setErrorMessage(tStudy("exp.loadFailed", { error: msg }));
      } finally {
        setLoading(false);
        setRefreshing(false);
      }
    },
    [deploymentUrl, tStudy]
  );

  useEffect(() => {
    void loadLibrary(false);
  }, [loadLibrary]);

  const handleConfirmDelete = async () => {
    if (!pendingDelete || !deploymentUrl) return;
    const targetId = pendingDelete.id;
    setDeletingId(targetId);
    try {
      await deleteSearchExperience(deploymentUrl, targetId);
      toast.success(tStudy("exp.deleted"));
      setPendingDelete(null);
      await loadLibrary(true);
    } catch (err) {
      const msg = err instanceof Error ? err.message : String(err);
      toast.error(tStudy("exp.deleteFailed", { error: msg }));
    } finally {
      setDeletingId(null);
    }
  };

  const handleRestore = async (entryId: string) => {
    if (!deploymentUrl) return;
    setRestoringId(entryId);
    try {
      await restoreSearchExperience(deploymentUrl, entryId);
      toast.success(tStudy("exp.restored"));
      await loadLibrary(true);
    } catch (err) {
      const msg = err instanceof Error ? err.message : String(err);
      toast.error(tStudy("exp.restoreFailed", { error: msg }));
    } finally {
      setRestoringId(null);
    }
  };

  return (
    <div
      data-testid="learned-experience-tab"
      className="flex min-h-0 flex-1 flex-col"
    >
      <SettingsPageFrame
        title={tStudy("exp.title")}
        toolbar={
          <ExperienceToolbar
            loading={loading}
            refreshing={refreshing}
            tStudy={tStudy}
            onRefresh={() => {
              void loadLibrary(true);
            }}
          />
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

        <ExperienceListBody
          loading={loading}
          overview={overview}
          deletingId={deletingId}
          restoringId={restoringId}
          tStudy={tStudy}
          onRequestDelete={setPendingDelete}
          onRestore={(entryId) => {
            void handleRestore(entryId);
          }}
        />
      </SettingsPageFrame>

      {pendingDelete && (
        <ConfirmModal
          title={tStudy("exp.deleteTitle")}
          message={tStudy("exp.deleteMessage")}
          confirmLabel={
            deletingId === pendingDelete.id
              ? tStudy("exp.deleting")
              : tStudy("exp.deleteConfirm")
          }
          cancelLabel={tStudy("exp.cancel")}
          busy={deletingId === pendingDelete.id}
          destructive
          container={portalContainer}
          onConfirm={() => {
            void handleConfirmDelete();
          }}
          onCancel={() => {
            if (!deletingId) setPendingDelete(null);
          }}
        />
      )}
    </div>
  );
}
