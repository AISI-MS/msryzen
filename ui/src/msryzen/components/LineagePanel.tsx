"use client";

import React, { useEffect, useMemo, useState } from "react";
import { Maximize2, Minimize2 } from "lucide-react";
import useSWR from "swr";
import { toast } from "sonner";
import { cn } from "@/lib/utils";
import { cancelRun, fetchLineage } from "@/msryzen/api/client";
import {
  LineageGraphCanvas,
  type LineageEmptyNotice,
} from "@/msryzen/components/LineageGraphCanvas";
import { RunDetailsCard } from "@/msryzen/components/RunDetailsCard";
import { useLocale } from "@/msryzen/i18n";
import { useLineageMessages } from "@/msryzen/i18n/lineage-messages";
import type { RunHighlightOverlay } from "@/msryzen/types";

type LineageScope = "thread" | "all";

type LineagePanelProps = {
  deploymentUrl: string;
  workspaceId: string | null;
  threadId: string | null;
  isActive?: boolean;
  focusRunId?: string | null;
  runHighlight?: RunHighlightOverlay | null;
  onClearFocusRun?: () => void;
  onPreviewFile: (path: string, previewHint?: string | null) => void;
};

function LineageScopeToggle(props: {
  scope: LineageScope;
  onChange: (scope: LineageScope) => void;
}) {
  const { scope, onChange } = props;
  const { t } = useLocale();
  const btnClass = (active: boolean) =>
    cn(
      "rounded px-2 py-0.5 transition-colors",
      active
        ? "bg-background font-medium text-foreground shadow-sm"
        : "text-muted-foreground hover:text-foreground"
    );

  return (
    <div
      role="group"
      className="inline-flex rounded-md border border-line bg-muted/50 p-0.5 text-[11px]"
    >
      <button
        type="button"
        onClick={() => onChange("thread")}
        className={btnClass(scope === "thread")}
      >
        {t("lineage.scope.thread")}
      </button>
      <button
        type="button"
        onClick={() => onChange("all")}
        className={btnClass(scope === "all")}
      >
        {t("lineage.scope.all")}
      </button>
    </div>
  );
}

const buildLineageSwrKey = (
  deploymentUrl: string,
  workspaceId: string | null,
  scope: LineageScope,
  threadId: string | null
) => {
  if (!deploymentUrl || !workspaceId) return null;
  if (scope === "thread" && !threadId) return null;
  const scopeKey = scope === "thread" ? threadId! : "ALL";
  return ["lineage", deploymentUrl, workspaceId, scopeKey] as const;
};

const resolveEmptyNotice = (params: {
  workspaceId: string | null;
  threadId: string | null;
  scope: LineageScope;
  error: unknown;
  nodeCount: number | null;
  t: (key: "lineage.noWorkspace" | "lineage.empty" | "lineage.emptyAll") => string;
}): LineageEmptyNotice | null => {
  const { workspaceId, threadId, scope, error, nodeCount, t } = params;
  if (!workspaceId) {
    return { message: t("lineage.noWorkspace") };
  }
  if (error) {
    return { message: String(error), isError: true };
  }
  if (scope === "thread" && !threadId) {
    return { message: t("lineage.empty") };
  }
  if (nodeCount === 0) {
    return {
      message: scope === "all" ? t("lineage.emptyAll") : t("lineage.empty"),
    };
  }
  return null;
};

export function LineagePanel(props: LineagePanelProps) {
  const {
    deploymentUrl,
    workspaceId,
    threadId,
    isActive = true,
    focusRunId,
    runHighlight,
    onClearFocusRun,
    onPreviewFile,
  } = props;
  const { t } = useLocale();
  const { tl } = useLineageMessages();
  const [scope, setScope] = useState<LineageScope>("thread");
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [cancellingId, setCancellingId] = useState<string | null>(null);
  const [isFullscreen, setIsFullscreen] = useState(false);

  useEffect(() => {
    if (!isActive) setIsFullscreen(false);
  }, [isActive]);

  const swrKey = buildLineageSwrKey(deploymentUrl, workspaceId, scope, threadId);

  const { data, error, mutate } = useSWR(
    swrKey,
    ([, url, wsId, scopeKey]) =>
      fetchLineage(url, wsId, scopeKey === "ALL" ? undefined : scopeKey),
    {
      dedupingInterval: 1000,
      refreshInterval: isActive ? 4000 : 0,
      revalidateOnFocus: isActive,
    }
  );

  // Trigger immediate SWR revalidation when locating a freshly finished run.
  useEffect(() => {
    if (focusRunId && swrKey) void mutate();
  }, [focusRunId, swrKey, mutate]);

  const selected = useMemo(
    () => data?.nodes.find((node) => node.run_id === selectedId) ?? null,
    [data, selectedId]
  );

  useEffect(() => {
    if (!isFullscreen) return;
    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key !== "Escape" || event.defaultPrevented) return;
      if (selected || document.querySelector('[role="dialog"], [role="alertdialog"]')) {
        return;
      }
      event.preventDefault();
      setIsFullscreen(false);
    };
    window.addEventListener("keydown", handleKeyDown);
    return () => window.removeEventListener("keydown", handleKeyDown);
  }, [isFullscreen, selected]);

  const emptyNotice = useMemo(
    () =>
      resolveEmptyNotice({
        workspaceId,
        threadId,
        scope,
        error,
        nodeCount: data ? data.nodes.length : null,
        t,
      }),
    [workspaceId, threadId, scope, error, data, t]
  );

  const handleCancelRun = async (targetId: string) => {
    if (!workspaceId || !deploymentUrl) return;
    setCancellingId(targetId);
    try {
      await cancelRun(deploymentUrl, workspaceId, targetId);
      toast.success(t("lineage.cancelSuccess"));
      await mutate();
    } catch (err) {
      const msg = err instanceof Error ? err.message : String(err);
      toast.error(t("lineage.cancelFailed", { error: msg }));
    } finally {
      setCancellingId(null);
    }
  };

  const handlePreviewFileFromCard = (
    path: string,
    previewHint?: string | null
  ) => {
    setIsFullscreen(false);
    onPreviewFile(path, previewHint);
  };

  // Keep the same DOM subtree across fullscreen toggles so React Flow state,
  // expanded batches, and selected node never unmount or reset.
  return (
    <div
      data-testid="lineage-panel"
      data-fullscreen={isFullscreen ? "true" : "false"}
      className={cn(
        "flex min-h-0 flex-col bg-background",
        isFullscreen ? "fixed inset-0 z-50 h-screen w-screen" : "h-full"
      )}
    >
      <div className="flex h-9 shrink-0 items-center justify-between gap-2 border-b border-line bg-card/60 px-2.5">
        <LineageScopeToggle scope={scope} onChange={setScope} />
        <button
          type="button"
          data-testid="lineage-fullscreen-toggle"
          onClick={() => setIsFullscreen((prev) => !prev)}
          title={isFullscreen ? tl("canvas.collapseHint") : tl("canvas.expandHint")}
          aria-label={isFullscreen ? tl("canvas.collapseHint") : tl("canvas.expandHint")}
          className="inline-flex h-7 items-center gap-1.5 rounded-md border border-line bg-background px-2 text-[11px] font-medium text-foreground transition-colors hover:bg-accent"
        >
          {isFullscreen ? (
            <Minimize2 className="h-3 w-3" />
          ) : (
            <Maximize2 className="h-3 w-3" />
          )}
          <span>
            {isFullscreen ? tl("canvas.collapse") : tl("canvas.expand")}
          </span>
        </button>
      </div>

      {/* Relative canvas overlay host keeps RunDetailsCard from resizing React Flow. */}
      <div className="relative flex min-h-0 flex-1 flex-col overflow-hidden">
        <LineageGraphCanvas
          data={data}
          selectedId={selectedId}
          focusRunId={focusRunId}
          runHighlight={runHighlight}
          emptyNotice={emptyNotice}
          isActive={isActive}
          onSelectNode={setSelectedId}
          onClearFocusRun={onClearFocusRun}
        />
        {selected && (
          <RunDetailsCard
            key={selected.run_id}
            run={selected}
            cancellingId={cancellingId}
            isActive={isActive}
            onPreviewFile={handlePreviewFileFromCard}
            onCancelRun={(targetId) => {
              void handleCancelRun(targetId);
            }}
            onClose={() => setSelectedId(null)}
          />
        )}
      </div>
    </div>
  );
}
