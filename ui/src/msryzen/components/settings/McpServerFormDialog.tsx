"use client";

import React, { useEffect, useState } from "react";
import { createPortal } from "react-dom";
import { CheckCircle2, Loader2, PlugZap, X, XCircle } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Textarea } from "@/components/ui/textarea";
import { cn } from "@/lib/utils";
import type {
  ExtensionsMessageKey,
  ExtensionsTranslator,
} from "@/msryzen/i18n/extensions-messages";
import {
  type McpImportEntry,
  type McpImportErrorCode,
  parseMcpImportJson,
} from "@/msryzen/lib/mcp-json-import";
import type {
  McpServerUpsertPayload,
  McpServerView,
  McpTestResult,
} from "@/msryzen/types";
import {
  buildMcpFormPayload,
  createInitialMcpDraft,
  type McpFormDraft,
} from "./mcp-form-helpers";
import { McpServerFormFields } from "./McpServerFormFields";

export type McpServerFormDialogProps = {
  editingServer: McpServerView | null;
  existingNames: ReadonlySet<string>;
  portalContainer: HTMLElement | null;
  te: ExtensionsTranslator;
  onClose: () => void;
  onTestDraft: (
    name: string,
    payload: McpServerUpsertPayload
  ) => Promise<McpTestResult>;
  onSaveSingle: (name: string, payload: McpServerUpsertPayload) => Promise<void>;
  onImportBatch: (entries: McpImportEntry[]) => Promise<void>;
};

type FormMode = "form" | "json";

const IMPORT_ERROR_KEYS: Record<McpImportErrorCode, ExtensionsMessageKey> = {
  empty_input: "form.err.emptyJson",
  invalid_json: "form.err.invalidJson",
  expected_object: "form.err.expectedObject",
  no_servers: "form.err.noServers",
  invalid_server_name: "form.err.entryName",
  invalid_server_config: "form.err.entryConfig",
  invalid_transport: "form.err.entryTransport",
  missing_url: "form.err.entryUrl",
  missing_command: "form.err.entryCommand",
  invalid_args: "form.err.entryArgs",
  invalid_string_map: "form.err.entryMap",
  invalid_timeout: "form.err.entryTimeout",
  invalid_enabled: "form.err.entryEnabled",
  duplicate_server_names: "form.err.duplicateImport",
};

function ModeSwitcher(props: {
  mode: FormMode;
  busy: boolean;
  te: ExtensionsTranslator;
  onSelect: (mode: FormMode) => void;
}) {
  const { mode, busy, te, onSelect } = props;
  return (
    <div className="inline-flex w-fit rounded-lg bg-muted p-0.5">
      {(["form", "json"] as const).map((tab) => {
        const active = mode === tab;
        return (
          <button
            key={tab}
            type="button"
            disabled={busy}
            aria-pressed={active}
            data-testid={`mcp-mode-${tab}`}
            onClick={() => onSelect(tab)}
            className={cn(
              "rounded-md px-3 py-1 text-xs transition-colors",
              active
                ? "bg-card font-medium text-foreground ring-1 ring-line"
                : "text-fg-muted hover:text-foreground"
            )}
          >
            {te(tab === "form" ? "form.modeForm" : "form.modeJson")}
          </button>
        );
      })}
    </div>
  );
}

function JsonImportEditor(props: {
  value: string;
  busy: boolean;
  te: ExtensionsTranslator;
  onChange: (value: string) => void;
}) {
  const { value, busy, te, onChange } = props;
  return (
    <div className="flex flex-col gap-1.5">
      <label
        htmlFor="mcp-json-input"
        className="text-xs font-medium text-foreground"
      >
        {te("form.jsonLabel")}
      </label>
      <Textarea
        id="mcp-json-input"
        data-testid="mcp-input-json"
        rows={10}
        value={value}
        disabled={busy}
        placeholder={te("form.jsonPlaceholder")}
        onChange={(event) => onChange(event.target.value)}
        className="font-mono text-xs shadow-none"
      />
      <p className="text-[11px] text-fg-subtle">{te("form.jsonHint")}</p>
    </div>
  );
}

function TestResultBanner(props: {
  result: McpTestResult;
  te: ExtensionsTranslator;
}) {
  const { result, te } = props;
  const message = result.ok
    ? te("mcp.testOk", {
        count: result.tools.length,
        latency: result.latency_ms,
      })
    : te("mcp.testFailed", {
        error: result.error_message ?? "Unknown error",
      });

  return (
    <div
      data-testid="mcp-form-test-result"
      className={cn(
        "flex items-start gap-2 rounded-lg border px-3 py-2 text-xs",
        result.ok
          ? "border-success/30 bg-success-soft text-success"
          : "border-danger/30 bg-danger-soft text-danger"
      )}
    >
      {result.ok ? (
        <CheckCircle2 className="mt-0.5 h-3.5 w-3.5 shrink-0" aria-hidden />
      ) : (
        <XCircle className="mt-0.5 h-3.5 w-3.5 shrink-0" aria-hidden />
      )}
      <span>{message}</span>
    </div>
  );
}

type DialogFooterProps = {
  mode: FormMode;
  testing: boolean;
  saving: boolean;
  te: ExtensionsTranslator;
  onTest: () => void;
  onCancel: () => void;
  onSubmit: () => void;
};

function McpDialogFooter(props: DialogFooterProps) {
  const { mode, testing, saving, te, onTest, onCancel, onSubmit } = props;
  const busy = testing || saving;
  let submitLabel = te("form.saveButton");
  if (saving) {
    submitLabel = te("form.saving");
  } else if (mode === "json") {
    submitLabel = te("form.importButton");
  }

  return (
    <div className="flex flex-wrap items-center justify-between gap-2 border-t border-line px-5 py-3.5">
      <div>
        {mode === "form" && (
          <Button
            type="button"
            variant="outline"
            size="sm"
            disabled={busy}
            data-testid="mcp-form-test-button"
            onClick={onTest}
          >
            {testing ? (
              <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden />
            ) : (
              <PlugZap className="h-3.5 w-3.5" aria-hidden />
            )}
            <span>{testing ? te("mcp.testing") : te("form.testButton")}</span>
          </Button>
        )}
      </div>
      <div className="flex items-center gap-2">
        <Button
          type="button"
          variant="outline"
          size="sm"
          disabled={busy}
          onClick={onCancel}
        >
          {te("form.cancel")}
        </Button>
        <Button
          type="button"
          size="sm"
          disabled={busy}
          data-testid="mcp-form-save-button"
          onClick={onSubmit}
        >
          {saving && (
            <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden />
          )}
          <span>{submitLabel}</span>
        </Button>
      </div>
    </div>
  );
}

function McpDialogHeader(props: {
  title: string;
  busy: boolean;
  cancelLabel: string;
  onClose: () => void;
}) {
  const { title, busy, cancelLabel, onClose } = props;
  return (
    <div className="flex items-center justify-between gap-2 border-b border-line px-5 py-3.5">
      <h3 className="text-base font-semibold text-foreground">{title}</h3>
      <Button
        type="button"
        variant="ghost"
        size="icon"
        disabled={busy}
        aria-label={cancelLabel}
        onClick={onClose}
        className="h-8 w-8 text-fg-muted hover:text-foreground"
      >
        <X className="h-4 w-4" aria-hidden />
      </Button>
    </div>
  );
}

const useEscapeDismiss = (busy: boolean, onClose: () => void) => {
  useEffect(() => {
    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key !== "Escape") return;
      if (event.isComposing || event.keyCode === 229) return;
      event.preventDefault();
      event.stopPropagation();
      if (!busy) onClose();
    };
    window.addEventListener("keydown", handleKeyDown, true);
    return () => window.removeEventListener("keydown", handleKeyDown, true);
  }, [busy, onClose]);
};

const useMcpDialogActions = (params: {
  mode: FormMode;
  draft: McpFormDraft;
  jsonText: string;
  editingServer: McpServerView | null;
  existingNames: ReadonlySet<string>;
  te: ExtensionsTranslator;
  onClose: () => void;
  onTestDraft: McpServerFormDialogProps["onTestDraft"];
  onSaveSingle: McpServerFormDialogProps["onSaveSingle"];
  onImportBatch: McpServerFormDialogProps["onImportBatch"];
}) => {
  const {
    mode,
    draft,
    jsonText,
    editingServer,
    existingNames,
    te,
    onClose,
    onTestDraft,
    onSaveSingle,
    onImportBatch,
  } = params;
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const [testResult, setTestResult] = useState<McpTestResult | null>(null);
  const [testing, setTesting] = useState(false);
  const [saving, setSaving] = useState(false);

  const runSafeSave = async (action: () => Promise<void>) => {
    setSaving(true);
    try {
      await action();
      onClose();
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : String(err));
    } finally {
      setSaving(false);
    }
  };

  const handleTest = async () => {
    const built = buildMcpFormPayload(draft, editingServer, existingNames, te);
    if (!built.ok) {
      setErrorMsg(built.error);
      return;
    }
    setTesting(true);
    setErrorMsg(null);
    setTestResult(null);
    try {
      setTestResult(await onTestDraft(built.name, built.payload));
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : String(err));
    } finally {
      setTesting(false);
    }
  };

  const handleSubmit = async () => {
    setErrorMsg(null);
    if (mode === "json") {
      const parsed = parseMcpImportJson(jsonText, existingNames);
      if (!parsed.ok) {
        setErrorMsg(
          te(IMPORT_ERROR_KEYS[parsed.code], { name: parsed.serverName ?? "" })
        );
        return;
      }
      await runSafeSave(() => onImportBatch(parsed.entries));
      return;
    }
    const built = buildMcpFormPayload(draft, editingServer, existingNames, te);
    if (!built.ok) {
      setErrorMsg(built.error);
      return;
    }
    await runSafeSave(() => onSaveSingle(built.name, built.payload));
  };

  return {
    errorMsg,
    setErrorMsg,
    testResult,
    setTestResult,
    testing,
    saving,
    handleTest,
    handleSubmit,
  };
};

export function McpServerFormDialog(props: McpServerFormDialogProps) {
  const {
    editingServer,
    existingNames,
    portalContainer,
    te,
    onClose,
    onTestDraft,
    onSaveSingle,
    onImportBatch,
  } = props;
  const isEditing = editingServer !== null;
  const [mode, setMode] = useState<FormMode>("form");
  const [draft, setDraft] = useState<McpFormDraft>(() =>
    createInitialMcpDraft(editingServer)
  );
  const [jsonText, setJsonText] = useState("");
  const actions = useMcpDialogActions({
    mode,
    draft,
    jsonText,
    editingServer,
    existingNames,
    te,
    onClose,
    onTestDraft,
    onSaveSingle,
    onImportBatch,
  });
  const busy = actions.testing || actions.saving;

  useEscapeDismiss(busy, onClose);

  const target =
    portalContainer ??
    (typeof document !== "undefined" ? document.body : null);
  if (!target) return null;
  const dialogTitle = isEditing ? te("form.editTitle") : te("form.addTitle");

  return createPortal(
    <div
      role="dialog"
      aria-modal="true"
      aria-label={dialogTitle}
      data-testid="mcp-server-form-dialog"
      className="fixed inset-0 z-[70] flex items-center justify-center bg-black/50 p-4"
      onClick={(event) => {
        if (event.target === event.currentTarget && !busy) onClose();
      }}
    >
      <div className="flex max-h-[85dvh] w-full max-w-xl flex-col overflow-hidden rounded-xl border border-line bg-card shadow-float">
        <McpDialogHeader
          title={dialogTitle}
          busy={busy}
          cancelLabel={te("form.cancel")}
          onClose={onClose}
        />

        <div className="flex flex-1 flex-col gap-4 overflow-y-auto px-5 py-4">
          {!isEditing && (
            <ModeSwitcher
              mode={mode}
              busy={busy}
              te={te}
              onSelect={(tab) => {
                setMode(tab);
                actions.setErrorMsg(null);
                actions.setTestResult(null);
              }}
            />
          )}
          {mode === "form" ? (
            <McpServerFormFields
              draft={draft}
              isEditing={isEditing}
              busy={busy}
              te={te}
              onPatch={(patch) => {
                setDraft((prev) => ({ ...prev, ...patch }));
                actions.setErrorMsg(null);
                actions.setTestResult(null);
              }}
            />
          ) : (
            <JsonImportEditor
              value={jsonText}
              busy={busy}
              te={te}
              onChange={(nextVal) => {
                setJsonText(nextVal);
                actions.setErrorMsg(null);
              }}
            />
          )}
          {actions.errorMsg && (
            <div
              role="alert"
              className="rounded-lg border border-danger/30 bg-danger-soft px-3 py-2 text-xs text-danger"
            >
              {actions.errorMsg}
            </div>
          )}
          {actions.testResult && (
            <TestResultBanner result={actions.testResult} te={te} />
          )}
        </div>

        <McpDialogFooter
          mode={mode}
          testing={actions.testing}
          saving={actions.saving}
          te={te}
          onTest={() => {
            void actions.handleTest();
          }}
          onCancel={onClose}
          onSubmit={() => {
            void actions.handleSubmit();
          }}
        />
      </div>
    </div>,
    target
  );
}
