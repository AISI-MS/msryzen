"use client";

import React, { useMemo, useState } from "react";
import { Button } from "@/components/ui/button";
import { Textarea } from "@/components/ui/textarea";
import {
  AlertCircle,
  AlertTriangle,
  Check,
  ChevronDown,
  ChevronRight,
  ShieldAlert,
  Terminal,
  X,
} from "lucide-react";
import { cn } from "@/lib/utils";
import { useToolMessages } from "@/msryzen/i18n/tool-messages";
import {
  buildBatchDecisionPayload,
  buildHitlDecisionsPayload,
  detectDangerousCommandPatterns,
  type HitlDecision,
  type HitlDecisionType,
  type HitlResumePayload,
  type NormalizedApprovalItem,
} from "@/msryzen/lib/hitl-protocol";
import {
  type ArgParseErrorCode,
  formatToolSummary,
  getToolVerb,
  initArgDrafts,
  validateAndParseArgs,
} from "@/msryzen/lib/tool-display";
import {
  SingleApprovalActions,
  ToolApprovalArgsEditor,
} from "@/app/components/ToolApprovalArgsEditor";

type ToolApprovalInterruptProps = {
  items: NormalizedApprovalItem[];
  onResume: (value: HitlResumePayload) => void;
  isLoading?: boolean;
  cardRef?: React.RefObject<HTMLDivElement | null>;
};

type DraftItemDecision = {
  type: HitlDecisionType;
  argDrafts: Record<string, string>;
  argErrors: Record<string, ArgParseErrorCode>;
  rejectMessage: string;
};

type KeyValueRow = { label: string; value: React.ReactNode };

const formatArgInline = (value: unknown): string => {
  if (typeof value === "string") return value;
  if (typeof value === "number" || typeof value === "boolean") {
    return String(value);
  }
  return JSON.stringify(value, null, 2);
};

const omitErrorKey = (
  errors: Record<string, ArgParseErrorCode>,
  key: string
): Record<string, ArgParseErrorCode> => {
  if (!(key in errors)) return errors;
  const next = { ...errors };
  delete next[key];
  return next;
};

function KeyValueRows(props: { rows: KeyValueRow[] }) {
  return (
    <dl className="space-y-1.5 rounded-lg border border-line bg-surface-2 px-3 py-2 text-xs">
      {props.rows.map((row) => (
        <div key={row.label} className="grid gap-x-3 sm:grid-cols-[minmax(0,7.5rem)_minmax(0,1fr)]">
          <dt className="truncate text-fg-subtle">{row.label}</dt>
          <dd className="min-w-0 whitespace-pre-wrap break-words font-mono text-secondary-foreground">
            {row.value}
          </dd>
        </div>
      ))}
    </dl>
  );
}

function ExecuteSummaryBody(props: { args: Record<string, unknown> }) {
  const { args } = props;
  const { tt } = useToolMessages();
  let command = "";
  if (typeof args.command === "string") command = args.command;
  else if (typeof args.commands === "string") command = args.commands;
  const dangerHits = useMemo(() => detectDangerousCommandPatterns(command), [command]);

  return (
    <div className="space-y-2">
      <div className="overflow-hidden rounded-lg border border-line bg-surface-2">
        <div className="flex items-center justify-between gap-2 border-b border-line px-2.5 py-1 text-xs text-fg-subtle">
          <span className="inline-flex items-center gap-1.5 font-mono">
            <Terminal className="h-3.5 w-3.5 shrink-0" aria-hidden="true" />
            <span>shell</span>
          </span>
          {dangerHits.length > 0 && (
            <span className="inline-flex items-center gap-1 rounded-full bg-danger-soft px-2 py-0.5 text-xs font-medium text-danger">
              <AlertTriangle className="h-3 w-3 shrink-0" aria-hidden="true" />
              <span>{tt("hitl.dangerCommandBadge")}</span>
            </span>
          )}
        </div>
        <pre className="m-0 max-h-36 overflow-auto whitespace-pre-wrap break-words px-3 py-2 font-mono text-xs leading-relaxed text-foreground">
          <span className="select-none text-fg-subtle" aria-hidden="true">$ </span>
          {command}
        </pre>
      </div>
      {dangerHits.length > 0 && (
        <div
          data-testid="danger-command-callout"
          className="flex items-start gap-2 rounded-lg border border-destructive/30 bg-danger-soft px-2.5 py-2 text-xs text-danger"
        >
          <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0" aria-hidden="true" />
          <div className="min-w-0 space-y-1">
            <p className="m-0 font-medium">{tt("hitl.dangerCommandHint")}</p>
            <div className="flex flex-wrap gap-1">
              {dangerHits.map((hit) => (
                <code
                  key={hit}
                  className="rounded bg-background/70 px-1.5 py-0.5 font-mono text-[11px] text-danger"
                >
                  {hit}
                </code>
              ))}
            </div>
          </div>
        </div>
      )}
    </div>
  );
}

function RunToolSummaryBody(props: { args: Record<string, unknown> }) {
  const { args } = props;
  const { tt } = useToolMessages();
  const rows: KeyValueRow[] = [];
  if (typeof args.tool === "string" && args.tool) {
    rows.push({
      label: tt("hitl.runToolName"),
      value: <span className="font-medium text-foreground">{args.tool}</span>,
    });
  }
  rows.push({
    label: tt("hitl.runToolMode"),
    value: args.background === true ? tt("hitl.runToolModeBg") : tt("hitl.runToolModeFg"),
  });
  const inputsVal = args.inputs ?? args.input;
  if (inputsVal !== undefined) {
    rows.push({ label: tt("hitl.runToolInputs"), value: formatArgInline(inputsVal) });
  }
  const otherEntries = Object.entries(args).filter(
    ([k]) => k !== "tool" && k !== "background" && k !== "inputs" && k !== "input"
  );
  if (otherEntries.length > 0) {
    rows.push({
      label: tt("hitl.runToolArgs"),
      value: (
        <div className="space-y-1">
          {otherEntries.map(([k, v]) => (
            <div key={k} className="break-words">
              <span className="text-fg-subtle">{k}: </span>
              <span>{formatArgInline(v)}</span>
            </div>
          ))}
        </div>
      ),
    });
  }
  return <KeyValueRows rows={rows} />;
}

function InstallPluginSummaryBody(props: { args: Record<string, unknown> }) {
  const { args } = props;
  const { tt } = useToolMessages();
  const rows: KeyValueRow[] = [];
  if (typeof args.plugin_id === "string" && args.plugin_id) {
    rows.push({
      label: tt("hitl.pluginId"),
      value: <span className="font-medium text-foreground">{args.plugin_id}</span>,
    });
  }
  if (typeof args.tool_id === "string" && args.tool_id) {
    rows.push({ label: tt("hitl.toolId"), value: args.tool_id });
  }
  if (typeof args.tool_location === "string" && args.tool_location) {
    rows.push({
      label: tt("hitl.toolLocation"),
      value: <span className="break-all">{args.tool_location}</span>,
    });
  }
  return (
    <div className="space-y-2">
      <div className="flex items-start gap-2 rounded-lg border border-warning/35 bg-warning-soft px-3 py-2 text-xs text-warning">
        <ShieldAlert className="mt-0.5 h-4 w-4 shrink-0" aria-hidden="true" />
        <div className="min-w-0 space-y-0.5">
          <p className="m-0 font-semibold">{tt("hitl.pluginRiskTitle")}</p>
          <p className="m-0 leading-relaxed">{tt("hitl.pluginRiskDesc")}</p>
        </div>
      </div>
      {rows.length > 0 && <KeyValueRows rows={rows} />}
    </div>
  );
}

function ApprovalItemSummary(props: { item: NormalizedApprovalItem }) {
  const { item } = props;
  const { tt } = useToolMessages();
  const [showRawJson, setShowRawJson] = useState(false);

  let body: React.ReactNode;
  if (item.name === "execute") {
    body = <ExecuteSummaryBody args={item.args} />;
  } else if (item.name === "run_tool") {
    body = <RunToolSummaryBody args={item.args} />;
  } else if (item.name === "install_user_plugin") {
    body = <InstallPluginSummaryBody args={item.args} />;
  } else {
    const entries = Object.entries(item.args);
    body =
      entries.length === 0 ? (
        <p className="m-0 text-xs text-fg-subtle">{tt("row.noParams")}</p>
      ) : (
        <KeyValueRows
          rows={entries.map(([key, value]) => ({ label: key, value: formatArgInline(value) }))}
        />
      );
  }

  return (
    <div className="space-y-2">
      {body}
      <div>
        <button
          type="button"
          onClick={() => setShowRawJson((prev) => !prev)}
          aria-expanded={showRawJson}
          className="inline-flex items-center gap-1 rounded px-1 py-0.5 text-xs text-fg-subtle transition-colors hover:bg-hover hover:text-foreground"
        >
          {showRawJson ? (
            <ChevronDown className="h-3.5 w-3.5" aria-hidden="true" />
          ) : (
            <ChevronRight className="h-3.5 w-3.5" aria-hidden="true" />
          )}
          <span>{showRawJson ? tt("hitl.hideRawJson") : tt("hitl.showRawJson")}</span>
        </button>
        {showRawJson && (
          <pre className="mt-1.5 max-h-44 overflow-auto whitespace-pre-wrap break-all rounded-md border border-line bg-surface-2 p-2.5 font-mono text-xs text-secondary-foreground">
            {JSON.stringify(item.args, null, 2)}
          </pre>
        )}
      </div>
    </div>
  );
}

type SingleApprovalCardProps = {
  item: NormalizedApprovalItem;
  onResume: (value: HitlResumePayload) => void;
  isLoading?: boolean;
};

function SingleApprovalCard(props: SingleApprovalCardProps) {
  const { item, onResume, isLoading } = props;
  const { locale, tt } = useToolMessages();
  const [mode, setMode] = useState<"review" | "edit" | "reject">("review");
  const [argDrafts, setArgDrafts] = useState<Record<string, string>>({});
  const [argErrors, setArgErrors] = useState<Record<string, ArgParseErrorCode>>({});
  const [rejectMessage, setRejectMessage] = useState("");

  const verb = getToolVerb(item.name, locale);
  const summary = formatToolSummary(item.name, item.args, locale);

  const resetMode = () => {
    setMode("review");
    setArgErrors({});
    setRejectMessage("");
  };

  const handleSaveEdit = () => {
    const validated = validateAndParseArgs(item.args, argDrafts);
    if (!validated.ok) {
      setArgErrors(validated.errors);
      return;
    }
    setArgErrors({});
    onResume(
      buildHitlDecisionsPayload([item], [
        { type: "edit", edited_action: { name: item.name, args: validated.args } },
      ])
    );
  };

  return (
    <div className="space-y-3">
      <div className="flex items-center gap-2 text-sm">
        <span className="font-medium text-foreground">{verb}</span>
        {summary && (
          <span className="min-w-0 flex-1 truncate font-mono text-xs text-fg-subtle">{summary}</span>
        )}
      </div>

      {mode === "edit" ? (
        <ToolApprovalArgsEditor
          originalArgs={item.args}
          drafts={argDrafts}
          errors={argErrors}
          disabled={isLoading}
          onChange={(key, raw) => {
            setArgDrafts((prev) => ({ ...prev, [key]: raw }));
            setArgErrors((prev) => omitErrorKey(prev, key));
          }}
        />
      ) : (
        <ApprovalItemSummary item={item} />
      )}

      {mode === "reject" && (
        <div className="space-y-1.5">
          <label className="block text-xs font-medium text-foreground">{tt("hitl.rejectReasonOptional")}</label>
          <Textarea
            value={rejectMessage}
            onChange={(e) => setRejectMessage(e.target.value)}
            placeholder={tt("hitl.rejectReasonPlaceholder")}
            className="text-xs"
            rows={2}
            disabled={isLoading}
          />
        </div>
      )}

      <div className="flex flex-wrap items-center justify-end gap-2 pt-0.5">
        <SingleApprovalActions
          item={item}
          mode={mode}
          isLoading={isLoading}
          onCancel={resetMode}
          onStartEdit={() => {
            setArgDrafts(initArgDrafts(item.args));
            setArgErrors({});
            setMode("edit");
          }}
          onStartReject={() => setMode("reject")}
          onApprove={() => onResume(buildHitlDecisionsPayload([item], [{ type: "approve" }]))}
          onSaveEdit={handleSaveEdit}
          onConfirmReject={() =>
            onResume(buildHitlDecisionsPayload([item], [{ type: "reject", message: rejectMessage }]))
          }
        />
      </div>
    </div>
  );
}

type MultiApprovalItemRowProps = {
  item: NormalizedApprovalItem;
  index: number;
  draft: DraftItemDecision;
  isLoading?: boolean;
  onUpdate: (updater: (prev: DraftItemDecision) => DraftItemDecision) => void;
};

function MultiApprovalItemRow(props: MultiApprovalItemRowProps) {
  const { item, index, draft, isLoading, onUpdate } = props;
  const { locale, tt } = useToolMessages();
  const verb = getToolVerb(item.name, locale);
  const summary = formatToolSummary(item.name, item.args, locale);

  return (
    <div className="space-y-2 rounded-xl border border-line bg-background p-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex min-w-0 items-center gap-2 text-xs">
          <span className="rounded bg-muted px-1.5 py-0.5 font-medium text-fg-muted">
            {tt("hitl.itemIndex", { index: index + 1 })}
          </span>
          <span className="font-medium text-foreground">{verb}</span>
          {summary && (
            <span className="min-w-0 truncate font-mono text-fg-subtle">{summary}</span>
          )}
        </div>
        <div className="flex shrink-0 items-center gap-1">
          {item.allowedDecisions.map((choice) => {
            const active = draft.type === choice;
            let label = tt("hitl.decisionReject");
            if (choice === "approve") label = tt("hitl.decisionApprove");
            else if (choice === "edit") label = tt("hitl.decisionEdit");
            return (
              <button
                key={choice}
                type="button"
                disabled={isLoading}
                onClick={() =>
                  onUpdate((prev) => ({
                    ...prev,
                    type: choice,
                    argErrors: choice === "edit" ? prev.argErrors : {},
                  }))
                }
                className={cn(
                  "rounded-md border px-2 py-0.5 text-xs font-medium transition-colors",
                  active && choice === "approve" && "border-primary bg-primary text-primary-foreground",
                  active && choice === "edit" && "border-line-strong bg-selected text-foreground",
                  active && choice === "reject" && "border-destructive bg-danger-soft text-danger",
                  !active && "border-line bg-card text-fg-muted hover:bg-hover hover:text-foreground"
                )}
              >
                {label}
              </button>
            );
          })}
        </div>
      </div>

      {draft.type === "edit" ? (
        <ToolApprovalArgsEditor
          originalArgs={item.args}
          drafts={draft.argDrafts}
          errors={draft.argErrors}
          disabled={isLoading}
          onChange={(key, raw) =>
            onUpdate((prev) => ({
              ...prev,
              argDrafts: { ...prev.argDrafts, [key]: raw },
              argErrors: omitErrorKey(prev.argErrors, key),
            }))
          }
        />
      ) : (
        <ApprovalItemSummary item={item} />
      )}

      {draft.type === "reject" && (
        <Textarea
          value={draft.rejectMessage}
          onChange={(e) => onUpdate((prev) => ({ ...prev, rejectMessage: e.target.value }))}
          placeholder={tt("hitl.rejectReasonPlaceholder")}
          className="text-xs"
          rows={2}
          disabled={isLoading}
        />
      )}
    </div>
  );
}

type MultiApprovalCardProps = {
  items: NormalizedApprovalItem[];
  onResume: (value: HitlResumePayload) => void;
  isLoading?: boolean;
};

function MultiApprovalCard(props: MultiApprovalCardProps) {
  const { items, onResume, isLoading } = props;
  const { tt } = useToolMessages();
  const [drafts, setDrafts] = useState<DraftItemDecision[]>(() =>
    items.map((item) => ({
      type: item.allowedDecisions.includes("approve")
        ? "approve"
        : item.allowedDecisions[0] ?? "approve",
      argDrafts: initArgDrafts(item.args),
      argErrors: {},
      rejectMessage: "",
    }))
  );

  const allAllowApprove = items.every((it) => it.allowedDecisions.includes("approve"));
  const allAllowReject = items.every((it) => it.allowedDecisions.includes("reject"));
  const hasCustomChoices = drafts.some(
    (d) => d.type !== "approve" || d.rejectMessage.trim().length > 0
  );

  const handleSubmitCustom = () => {
    let hasError = false;
    const nextErrors: Array<Record<string, ArgParseErrorCode>> = [];
    const decisions: HitlDecision[] = items.map((item, idx) => {
      const draft = drafts[idx];
      if (!draft || draft.type === "approve") {
        nextErrors.push({});
        return { type: "approve" };
      }
      if (draft.type === "reject") {
        nextErrors.push({});
        return { type: "reject", message: draft.rejectMessage };
      }
      const validated = validateAndParseArgs(item.args, draft.argDrafts);
      if (!validated.ok) {
        hasError = true;
        nextErrors.push(validated.errors);
        return { type: "approve" };
      }
      nextErrors.push({});
      return { type: "edit", edited_action: { name: item.name, args: validated.args } };
    });
    if (hasError) {
      setDrafts((prev) => prev.map((d, i) => ({ ...d, argErrors: nextErrors[i] ?? {} })));
      return;
    }
    onResume(buildHitlDecisionsPayload(items, decisions));
  };

  return (
    <div className="space-y-3">
      <div className="space-y-2.5">
        {items.map((item, idx) => (
          <MultiApprovalItemRow
            key={`${item.name}-${idx}`}
            item={item}
            index={idx}
            draft={drafts[idx]}
            isLoading={isLoading}
            onUpdate={(updater) =>
              setDrafts((prev) => prev.map((d, i) => (i === idx ? updater(d) : d)))
            }
          />
        ))}
      </div>

      <div className="flex flex-wrap items-center justify-end gap-2 border-t border-line pt-2.5">
        {allAllowReject && (
          <Button
            type="button"
            variant="outline"
            size="sm"
            disabled={isLoading}
            onClick={() => onResume(buildBatchDecisionPayload(items, "reject"))}
            className="border-line text-destructive hover:bg-danger-soft"
          >
            <X className="h-3.5 w-3.5" />
            {tt("hitl.rejectAll")}
          </Button>
        )}
        {(hasCustomChoices || allAllowApprove) && (
          <Button
            type="button"
            variant="default"
            size="sm"
            data-testid="approval-approve"
            disabled={isLoading}
            onClick={
              hasCustomChoices
                ? handleSubmitCustom
                : () => onResume(buildBatchDecisionPayload(items, "approve"))
            }
          >
            <Check className="h-3.5 w-3.5" />
            {hasCustomChoices
              ? tt("hitl.submitDecisions", { count: items.length })
              : tt("hitl.approveAll")}
          </Button>
        )}
      </div>
    </div>
  );
}

export function ToolApprovalInterrupt(props: ToolApprovalInterruptProps) {
  const { items, onResume, isLoading = false, cardRef } = props;
  const { tt } = useToolMessages();
  if (items.length === 0) return null;

  const isMulti = items.length > 1;
  const headerTitle = isMulti
    ? tt("hitl.titleMulti", { count: items.length })
    : tt("hitl.titleSingle");

  return (
    <div
      ref={cardRef}
      tabIndex={-1}
      data-testid="hitl-approval-card"
      className="mb-2.5 overflow-hidden rounded-2xl border border-line-strong bg-card text-foreground shadow-float outline-none focus-visible:ring-2 focus-visible:ring-ring"
    >
      <div className="flex items-center gap-2 border-b border-line bg-surface-2 px-4 py-2.5">
        <AlertCircle className="h-4 w-4 shrink-0 text-warning" aria-hidden="true" />
        <span className="text-xs font-semibold text-foreground">{headerTitle}</span>
      </div>
      <div className="max-h-[45vh] overflow-y-auto px-4 py-3">
        {isMulti ? (
          <MultiApprovalCard items={items} onResume={onResume} isLoading={isLoading} />
        ) : (
          <SingleApprovalCard item={items[0]} onResume={onResume} isLoading={isLoading} />
        )}
      </div>
    </div>
  );
}
