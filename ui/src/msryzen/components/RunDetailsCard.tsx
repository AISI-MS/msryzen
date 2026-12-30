"use client";

import React, { useEffect, useMemo, useRef, useState } from "react";
import {
  AlertCircle,
  AlertTriangle,
  Check,
  CheckCircle2,
  ChevronDown,
  ChevronRight,
  Clock,
  Copy,
  FileText,
  Folder,
  Globe,
  Loader2,
  Maximize2,
  Minimize2,
  Square,
  Table2,
  X,
} from "lucide-react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { cn } from "@/lib/utils";
import { type MessageKey, useLocale } from "@/msryzen/i18n";
import { useLineageMessages } from "@/msryzen/i18n/lineage-messages";
import {
  detectPreviewKind,
  formatDuration,
  getFileName,
  isHtmlReportDirName,
} from "@/msryzen/lib/file-preview";
import {
  abbreviateId,
  getErrorFirstLine,
  normalizeRunStatus,
  type NormalizedRunStatus,
} from "@/msryzen/lib/lineage-view";
import type { RunNode, RunOutput } from "@/msryzen/types";

type RunDetailsCardProps = {
  run: RunNode;
  cancellingId?: string | null;
  isActive?: boolean;
  onPreviewFile: (path: string, previewHint?: string | null) => void;
  onCancelRun?: (targetId: string) => void;
  onClose?: () => void;
};

const DEFAULT_DRAWER_HEIGHT_PX = 360;
const MIN_DRAWER_HEIGHT_PX = 180;
const DRAWER_INSET_PX = 24;

const ACTIVE_STATUSES = new Set<string>(["running", "queued", "pending"]);

const STATUS_LABEL_KEY: Record<string, MessageKey> = {
  pending: "toolRun.status.pending",
  queued: "toolRun.status.queued",
  running: "toolRun.status.running",
  completed: "toolRun.status.completed",
  success: "toolRun.status.success",
  error: "toolRun.status.error",
  partial_error: "toolRun.status.partial_error",
  cancelled: "toolRun.status.cancelled",
};

const STATUS_BADGE_CLASS: Record<NormalizedRunStatus, string> = {
  pending: "bg-warning-soft text-warning",
  running: "bg-primary/15 text-primary",
  completed: "bg-success-soft text-success",
  error: "bg-danger-soft text-danger",
  cancelled: "bg-muted text-muted-foreground",
};

const outputKind = (output: RunOutput): string => output.type ?? output.kind;

const isHtmlOutput = (output: RunOutput): boolean => {
  const kind = outputKind(output).toLowerCase();
  return (
    kind === "html" ||
    kind === "html_report" ||
    isHtmlReportDirName(output.path)
  );
};

const isNonHtmlDirectory = (output: RunOutput): boolean =>
  output.path.endsWith("/") && !isHtmlOutput(output);

const formatParamValue = (value: unknown): string => {
  if (value === null) return "null";
  if (value === undefined) return "—";
  if (typeof value === "string") return value;
  if (typeof value === "number" || typeof value === "boolean") return String(value);
  return JSON.stringify(value);
};

function StatusBadge(props: { status: string }) {
  const { status } = props;
  const { t } = useLocale();
  const normalized = normalizeRunStatus(status);
  const labelKey = STATUS_LABEL_KEY[status];
  const label = labelKey ? t(labelKey) : status;

  let icon = <Clock className="h-3 w-3 shrink-0" />;
  if (normalized === "running") icon = <Loader2 className="h-3 w-3 shrink-0 animate-spin" />;
  else if (normalized === "completed") icon = <CheckCircle2 className="h-3 w-3 shrink-0" />;
  else if (normalized === "error") icon = <AlertCircle className="h-3 w-3 shrink-0" />;
  else if (normalized === "cancelled") icon = <Square className="h-2.5 w-2.5 shrink-0" />;

  return (
    <span className={cn("inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-[11px] font-medium", STATUS_BADGE_CLASS[normalized])}>
      {icon}
      <span>{label}</span>
    </span>
  );
}

function RunErrorBanner(props: { errorCode?: string | null; errorMessage?: string | null }) {
  const { errorCode, errorMessage } = props;
  const { tl } = useLineageMessages();
  const [expanded, setExpanded] = useState(false);

  if (!errorCode && !errorMessage) return null;
  const firstLine = getErrorFirstLine(errorMessage);
  const isMultiline = Boolean(errorMessage && (errorMessage.includes("\n") || errorMessage.length > 120));

  return (
    <div className="mb-3 rounded-md border border-danger/40 bg-danger-soft px-2.5 py-2 text-xs text-danger">
      <div className="flex items-start justify-between gap-2">
        <div className="flex min-w-0 items-start gap-1.5">
          <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0" />
          <div className="min-w-0 font-medium">
            {errorCode ? `[${errorCode}] ` : ""}
            {firstLine ?? tl("details.errorTitle")}
          </div>
        </div>
        {isMultiline && (
          <button
            type="button"
            onClick={() => setExpanded((prev) => !prev)}
            className="shrink-0 rounded px-1.5 py-0.5 text-[10px] font-medium underline-offset-2 hover:underline"
          >
            {expanded ? tl("details.showLess") : tl("details.showMore")}
          </button>
        )}
      </div>
      {expanded && errorMessage && (
        <pre className="mt-2 max-h-36 overflow-auto whitespace-pre-wrap break-all rounded bg-card/70 p-2 font-mono text-[11px] text-danger">
          {errorMessage}
        </pre>
      )}
    </div>
  );
}

function RunActionBar(props: {
  run: RunNode;
  cancellingId?: string | null;
  onPreviewFile: (path: string, previewHint?: string | null) => void;
  onCancelRun?: (targetId: string) => void;
}) {
  const { run, cancellingId, onPreviewFile, onCancelRun } = props;
  const { t } = useLocale();
  const { tl } = useLineageMessages();
  const isActive = ACTIVE_STATUSES.has(run.status);
  const logPath = run.log || `/runs/${run.run_id}/run.log`;
  const isCancellingRun = cancellingId === run.run_id;
  const isCancellingBatch = Boolean(run.batch_id) && cancellingId === run.batch_id;

  return (
    <div className="mb-3 flex flex-wrap items-center gap-1.5">
      <Button type="button" variant="outline" size="sm" className="h-7 px-2 text-xs" onClick={() => onPreviewFile(logPath, "text")}>
        <FileText className="mr-1 h-3.5 w-3.5" />
        {tl("details.viewLog")}
      </Button>
      {isActive && !run.batch_id && onCancelRun && (
        <Button type="button" variant="destructive" size="sm" className="h-7 px-2 text-xs" disabled={Boolean(cancellingId)} onClick={() => onCancelRun(run.run_id)}>
          {isCancellingRun ? <Loader2 className="mr-1 h-3.5 w-3.5 animate-spin" /> : <Square className="mr-1 h-3 w-3" />}
          {isCancellingRun ? t("lineage.cancelling") : t("lineage.cancelRun")}
        </Button>
      )}
      {isActive && run.batch_id && onCancelRun && (
        <Button
          type="button"
          variant="outline"
          size="sm"
          className="h-7 border-destructive/50 px-2 text-xs text-destructive hover:bg-destructive/10"
          disabled={Boolean(cancellingId)}
          onClick={() => run.batch_id && onCancelRun(run.batch_id)}
        >
          {isCancellingBatch ? <Loader2 className="mr-1 h-3.5 w-3.5 animate-spin" /> : <Square className="mr-1 h-3 w-3" />}
          {t("lineage.cancelBatch")}
        </Button>
      )}
    </div>
  );
}

function RunParamsSection(props: { params: Record<string, unknown> }) {
  const { params } = props;
  const { t } = useLocale();
  const { tl } = useLineageMessages();
  const entries = useMemo(() => Object.entries(params), [params]);
  const [open, setOpen] = useState(true);
  const [copied, setCopied] = useState(false);

  const handleCopyJson = async () => {
    try {
      await navigator.clipboard.writeText(JSON.stringify(params, null, 2));
      setCopied(true);
      toast.success(tl("details.copiedJson"));
      window.setTimeout(() => setCopied(false), 1500);
    } catch {
      // Clipboard API may be unavailable in insecure contexts.
    }
  };

  return (
    <div className="mb-3 rounded-md border border-line bg-surface/50">
      <div className="flex items-center justify-between gap-2 px-2.5 py-1.5">
        <button type="button" onClick={() => setOpen((prev) => !prev)} className="flex items-center gap-1.5 text-xs font-medium text-foreground">
          {open ? <ChevronDown className="h-3.5 w-3.5 text-muted-foreground" /> : <ChevronRight className="h-3.5 w-3.5 text-muted-foreground" />}
          <span>{t("lineage.parameters")}</span>
          <span className="rounded bg-muted px-1.5 py-0.5 font-mono text-[10px] text-muted-foreground">{entries.length}</span>
        </button>
        {entries.length > 0 && (
          <button
            type="button"
            onClick={() => void handleCopyJson()}
            className="inline-flex items-center gap-1 rounded border border-line bg-card px-1.5 py-0.5 text-[10px] font-medium text-muted-foreground transition-colors hover:bg-hover hover:text-foreground"
          >
            {copied ? <Check className="h-3 w-3 text-success" /> : <Copy className="h-3 w-3" />}
            <span>{tl("details.copyJson")}</span>
          </button>
        )}
      </div>
      {open && (
        <div className="border-t border-line/80">
          {entries.length === 0 ? (
            <p className="px-2.5 py-2 text-[11px] text-muted-foreground">{tl("details.noParams")}</p>
          ) : (
            <div className="max-h-40 overflow-auto">
              <table className="w-full border-collapse text-[11px]">
                <thead>
                  <tr className="border-b border-line/70 bg-muted/40 text-left text-[10px] text-muted-foreground">
                    <th className="w-[38%] px-2.5 py-1 font-medium">{tl("details.paramKey")}</th>
                    <th className="px-2.5 py-1 font-medium">{tl("details.paramValue")}</th>
                  </tr>
                </thead>
                <tbody>
                  {entries.map(([key, value]) => (
                    <tr key={key} className="border-b border-line/50 last:border-b-0">
                      <td className="px-2.5 py-1 align-top font-mono text-muted-foreground">{key}</td>
                      <td className="break-all px-2.5 py-1 align-top font-mono text-foreground">{formatParamValue(value)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </div>
      )}
    </div>
  );
}

function RunInputList(props: {
  inputs: Record<string, Array<{ path: string; parent_run: string | null }>>;
  onPreviewFile: (path: string, previewHint?: string | null) => void;
}) {
  const { inputs, onPreviewFile } = props;
  const { tl } = useLineageMessages();
  const rows = Object.entries(inputs).flatMap(([slot, items]) =>
    items.map((item) => ({ slot, path: item.path }))
  );

  if (rows.length === 0) {
    return (
      <p className="mb-3 text-[11px] text-muted-foreground">
        {tl("details.noInputs")}
      </p>
    );
  }

  return (
    <div className="mb-3 flex flex-wrap gap-1.5">
      {rows.map((row) => (
        <button
          key={`${row.slot}:${row.path}`}
          type="button"
          title={row.path}
          onClick={() => onPreviewFile(row.path)}
          className="inline-flex max-w-full items-center gap-1.5 rounded-md border border-line bg-surface px-2 py-1 text-left text-[11px] text-foreground transition-colors hover:bg-accent"
        >
          <FileText className="h-3 w-3 shrink-0 text-muted-foreground" />
          <span className="shrink-0 rounded bg-muted px-1 py-0.5 font-mono text-[10px] text-muted-foreground">
            {row.slot}
          </span>
          <span className="truncate font-mono">{getFileName(row.path)}</span>
        </button>
      ))}
    </div>
  );
}

function RunOutputList(props: {
  outputs: RunOutput[];
  onPreviewFile: (path: string, previewHint?: string | null) => void;
}) {
  const { outputs, onPreviewFile } = props;
  const { tl } = useLineageMessages();

  if (outputs.length === 0) {
    return (
      <p className="text-[11px] text-muted-foreground">
        {tl("details.noOutputs")}
      </p>
    );
  }

  return (
    <div className="flex flex-wrap gap-1.5">
      {outputs.map((output) => {
        const kind = outputKind(output);
        const htmlReport = isHtmlOutput(output);
        const dirOnly = isNonHtmlDirectory(output);
        const previewKind = detectPreviewKind(output.path, kind);
        const isTable = previewKind === "table";

        if (dirOnly) {
          return (
            <span
              key={output.path}
              title={output.path}
              className="inline-flex max-w-full items-center gap-1.5 rounded-md border border-line bg-muted/40 px-2 py-1 text-[11px] text-muted-foreground"
            >
              <Folder className="h-3 w-3 shrink-0" />
              <span className="rounded bg-muted px-1 py-0.5 text-[10px]">
                {tl("details.outputKind.dir")}
              </span>
              <span className="truncate font-mono">
                {getFileName(output.path)}
              </span>
            </span>
          );
        }

        let icon = <FileText className="h-3 w-3 shrink-0 text-muted-foreground" />;
        let badge = tl("details.outputKind.file");
        let badgeClass = "bg-muted text-muted-foreground";
        if (htmlReport) {
          icon = <Globe className="h-3 w-3 shrink-0 text-primary" />;
          badge = tl("details.outputKind.html");
          badgeClass = "bg-primary/15 text-primary";
        } else if (isTable) {
          icon = <Table2 className="h-3 w-3 shrink-0 text-success" />;
          badge = tl("details.outputKind.table");
          badgeClass = "bg-success-soft text-success";
        }

        return (
          <button
            key={output.path}
            type="button"
            title={output.path}
            onClick={() =>
              onPreviewFile(output.path, htmlReport ? "html" : kind)
            }
            className="inline-flex max-w-full items-center gap-1.5 rounded-md border border-line bg-surface px-2 py-1 text-left text-[11px] text-foreground transition-colors hover:border-primary/40 hover:bg-accent"
          >
            {icon}
            <span
              className={cn(
                "shrink-0 rounded px-1 py-0.5 text-[10px] font-medium",
                badgeClass
              )}
            >
              {badge}
            </span>
            <span className="truncate font-mono">
              {getFileName(output.path)}
            </span>
          </button>
        );
      })}
    </div>
  );
}

function RunDetailsHeader(props: {
  run: RunNode;
  durationText: string;
  copiedId: boolean;
  maximized: boolean;
  onCopyRunId: () => void;
  onToggleMaximize: () => void;
  onClose?: () => void;
}) {
  const { run, durationText, copiedId, maximized, onCopyRunId, onToggleMaximize, onClose } = props;
  const { t } = useLocale();
  const { tl } = useLineageMessages();
  const maxLabel = maximized ? tl("details.restore") : tl("details.maximize");
  const iconBtnCls =
    "inline-flex h-6 w-6 items-center justify-center rounded text-muted-foreground transition-colors hover:bg-hover hover:text-foreground";

  return (
    <div className="flex shrink-0 flex-wrap items-center justify-between gap-2 border-b border-line px-4 pb-2.5">
      <div className="flex min-w-0 flex-wrap items-center gap-2">
        <span className="text-sm font-semibold text-foreground">{run.tool}</span>
        {run.version && (
          <span className="font-mono text-[11px] text-muted-foreground">{run.version}</span>
        )}
        <StatusBadge status={run.status} />
        {run.batch_id && (
          <span
            title={run.batch_id}
            className="rounded border border-line bg-surface px-1.5 py-0.5 font-mono text-[10px] text-muted-foreground"
          >
            {tl("details.batchId")}: {abbreviateId(run.batch_id, 10)}
          </span>
        )}
      </div>
      <div className="flex items-center gap-1.5 text-[11px] text-muted-foreground">
        <span className="inline-flex items-center gap-1 font-mono tabular-nums">
          <Clock className="h-3 w-3" />
          {t("lineage.duration")}: {durationText}
        </span>
        <button
          type="button"
          onClick={onCopyRunId}
          title={`${tl("details.copyRunId")}: ${run.run_id}`}
          aria-label={tl("details.copyRunId")}
          className="inline-flex items-center gap-1 rounded border border-line bg-surface px-1.5 py-0.5 font-mono text-[10px] text-foreground transition-colors hover:bg-hover"
        >
          <span>{abbreviateId(run.run_id, 14)}</span>
          {copiedId ? <Check className="h-2.5 w-2.5 text-success" /> : <Copy className="h-2.5 w-2.5 text-muted-foreground" />}
        </button>
        <button type="button" onClick={onToggleMaximize} title={maxLabel} aria-label={maxLabel} className={iconBtnCls}>
          {maximized ? <Minimize2 className="h-3.5 w-3.5" /> : <Maximize2 className="h-3.5 w-3.5" />}
        </button>
        {onClose && (
          <button type="button" onClick={onClose} title={tl("details.close")} aria-label={tl("details.close")} className={iconBtnCls}>
            <X className="h-3.5 w-3.5" />
          </button>
        )}
      </div>
    </div>
  );
}

export function RunDetailsCard(props: RunDetailsCardProps) {
  const { run, cancellingId, isActive = true, onPreviewFile, onCancelRun, onClose } = props;
  const { t } = useLocale();
  const { tl } = useLineageMessages();
  const cardRef = useRef<HTMLDivElement>(null);
  const resizeCleanupRef = useRef<(() => void) | null>(null);
  const [copiedId, setCopiedId] = useState(false);
  const [drawerHeight, setDrawerHeight] = useState(DEFAULT_DRAWER_HEIGHT_PX);
  const [maximized, setMaximized] = useState(false);

  useEffect(() => () => { resizeCleanupRef.current?.(); }, []);

  useEffect(() => {
    if (!onClose || !isActive) return;
    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key !== "Escape" || event.defaultPrevented) return;
      if (document.querySelector('[role="dialog"], [role="alertdialog"]')) return;
      event.preventDefault();
      onClose();
    };
    window.addEventListener("keydown", handleKeyDown, { capture: true });
    return () => window.removeEventListener("keydown", handleKeyDown, { capture: true });
  }, [onClose, isActive]);

  const handleResizeStart = (event: React.PointerEvent<HTMLDivElement>) => {
    event.preventDefault();
    resizeCleanupRef.current?.();
    const handleEl = event.currentTarget;
    const pointerId = event.pointerId;
    const startY = event.clientY;
    const startHeight = cardRef.current?.offsetHeight ?? drawerHeight;
    const parentHeight =
      cardRef.current?.parentElement?.clientHeight ?? DEFAULT_DRAWER_HEIGHT_PX + 240;
    const maxHeight = Math.max(MIN_DRAWER_HEIGHT_PX, parentHeight - DRAWER_INSET_PX);
    const handleMove = (moveEvent: PointerEvent) => {
      const next = Math.round(startHeight + (startY - moveEvent.clientY));
      setMaximized(false);
      setDrawerHeight(Math.max(MIN_DRAWER_HEIGHT_PX, Math.min(maxHeight, next)));
    };
    const cleanup = () => {
      window.removeEventListener("pointermove", handleMove);
      window.removeEventListener("pointerup", cleanup);
      window.removeEventListener("pointercancel", cleanup);
      try {
        if (handleEl.hasPointerCapture?.(pointerId)) handleEl.releasePointerCapture(pointerId);
      } catch {
        // Ignore synthetic pointer release errors.
      }
      document.body.style.userSelect = "";
      resizeCleanupRef.current = null;
    };
    try {
      handleEl.setPointerCapture?.(pointerId);
    } catch {
      // Ignore synthetic pointer capture errors.
    }
    resizeCleanupRef.current = cleanup;
    document.body.style.userSelect = "none";
    window.addEventListener("pointermove", handleMove);
    window.addEventListener("pointerup", cleanup);
    window.addEventListener("pointercancel", cleanup);
  };

  const handleCopyRunId = async () => {
    try {
      await navigator.clipboard.writeText(run.run_id);
      setCopiedId(true);
      toast.success(tl("details.copiedRunId"));
      window.setTimeout(() => setCopiedId(false), 1500);
    } catch {
      // Clipboard API may be unavailable in insecure contexts.
    }
  };

  return (
    <div
      ref={cardRef}
      data-testid="lineage-run-details-drawer"
      style={maximized ? undefined : { height: `${drawerHeight}px` }}
      className={cn(
        "absolute inset-x-3 bottom-3 z-20 flex max-h-[calc(100%-1.5rem)] flex-col overflow-hidden rounded-xl border border-line bg-card/95 text-xs text-card-foreground shadow-float backdrop-blur",
        maximized && "top-3"
      )}
    >
      <div
        role="separator"
        aria-orientation="horizontal"
        aria-label={tl("details.resizeHandle")}
        title={tl("details.resizeHandle")}
        onPointerDown={handleResizeStart}
        className="group flex h-4 shrink-0 cursor-ns-resize touch-none items-center justify-center"
      >
        <span className="h-1 w-9 rounded-full bg-line-strong/80 transition-colors group-hover:bg-foreground/45" />
      </div>
      <RunDetailsHeader
        run={run}
        durationText={formatDuration(run.duration_s ?? run.elapsed_s)}
        copiedId={copiedId}
        maximized={maximized}
        onCopyRunId={() => void handleCopyRunId()}
        onToggleMaximize={() => setMaximized((prev) => !prev)}
        onClose={onClose}
      />
      <div className="min-h-0 flex-1 overflow-auto px-4 py-3">
        <RunErrorBanner errorCode={run.error_code} errorMessage={run.error_message} />
        <RunActionBar
          run={run}
          cancellingId={cancellingId}
          onPreviewFile={onPreviewFile}
          onCancelRun={onCancelRun}
        />
        <RunParamsSection params={run.params ?? {}} />
        <div className="mb-1.5 text-[11px] font-medium text-muted-foreground">
          {t("lineage.inputs")}
        </div>
        <RunInputList inputs={run.inputs ?? {}} onPreviewFile={onPreviewFile} />
        <div className="mb-1.5 text-[11px] font-medium text-muted-foreground">
          {t("lineage.outputs")}
        </div>
        <RunOutputList outputs={run.outputs ?? []} onPreviewFile={onPreviewFile} />
      </div>
    </div>
  );
}
