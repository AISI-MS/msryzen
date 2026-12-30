"use client";

import React from "react";
import { Input } from "@/components/ui/input";
import { Switch } from "@/components/ui/switch";
import { Textarea } from "@/components/ui/textarea";
import { cn } from "@/lib/utils";
import type { ExtensionsTranslator } from "@/msryzen/i18n/extensions-messages";
import type { McpFormDraft } from "./mcp-form-helpers";
import { McpKeyValueEditor } from "./McpKeyValueEditor";

export type McpServerFormFieldsProps = {
  draft: McpFormDraft;
  isEditing: boolean;
  busy: boolean;
  te: ExtensionsTranslator;
  onPatch: (patch: Partial<McpFormDraft>) => void;
};

type TransportFieldsProps = {
  draft: McpFormDraft;
  busy: boolean;
  te: ExtensionsTranslator;
  onPatch: (patch: Partial<McpFormDraft>) => void;
};

function HttpTransportFields(props: TransportFieldsProps) {
  const { draft, busy, te, onPatch } = props;
  return (
    <>
      <div className="flex flex-col gap-1">
        <label
          htmlFor="mcp-server-url"
          className="text-xs font-medium text-foreground"
        >
          {te("form.url")}
        </label>
        <Input
          id="mcp-server-url"
          data-testid="mcp-input-url"
          value={draft.url}
          disabled={busy}
          placeholder={te("form.urlPlaceholder")}
          onChange={(event) => onPatch({ url: event.target.value })}
          className="h-9 font-mono text-xs shadow-none"
        />
        <p className="text-[11px] text-fg-subtle">{te("form.urlHint")}</p>
      </div>
      <McpKeyValueEditor
        label={te("form.headers")}
        rows={draft.headerRows}
        disabled={busy}
        te={te}
        onChange={(headerRows) => onPatch({ headerRows })}
      />
    </>
  );
}

function StdioTransportFields(props: TransportFieldsProps) {
  const { draft, busy, te, onPatch } = props;
  return (
    <>
      <div className="flex flex-col gap-1">
        <label
          htmlFor="mcp-server-command"
          className="text-xs font-medium text-foreground"
        >
          {te("form.command")}
        </label>
        <Input
          id="mcp-server-command"
          data-testid="mcp-input-command"
          value={draft.command}
          disabled={busy}
          placeholder={te("form.commandPlaceholder")}
          onChange={(event) => onPatch({ command: event.target.value })}
          className="h-9 font-mono text-xs shadow-none"
        />
      </div>
      <div className="flex flex-col gap-1">
        <label
          htmlFor="mcp-server-args"
          className="text-xs font-medium text-foreground"
        >
          {te("form.args")}
        </label>
        <Textarea
          id="mcp-server-args"
          data-testid="mcp-input-args"
          rows={3}
          value={draft.argsText}
          disabled={busy}
          placeholder={te("form.argsPlaceholder")}
          onChange={(event) => onPatch({ argsText: event.target.value })}
          className="font-mono text-xs shadow-none"
        />
      </div>
      <McpKeyValueEditor
        label={te("form.env")}
        rows={draft.envRows}
        disabled={busy}
        te={te}
        onChange={(envRows) => onPatch({ envRows })}
      />
    </>
  );
}

export function McpServerFormFields(props: McpServerFormFieldsProps) {
  const { draft, isEditing, busy, te, onPatch } = props;

  return (
    <div className="flex flex-col gap-3.5">
      <div className="grid gap-3 sm:grid-cols-2">
        <div className="flex flex-col gap-1">
          <label
            htmlFor="mcp-server-name"
            className="text-xs font-medium text-foreground"
          >
            {te("form.name")}
          </label>
          <Input
            id="mcp-server-name"
            data-testid="mcp-input-name"
            value={draft.name}
            disabled={isEditing || busy}
            placeholder={te("form.namePlaceholder")}
            onChange={(event) => onPatch({ name: event.target.value })}
            className="h-9 font-mono text-xs shadow-none"
          />
          <p className="text-[11px] text-fg-subtle">{te("form.nameHint")}</p>
        </div>

        <div className="flex flex-col gap-1">
          <span className="text-xs font-medium text-foreground">
            {te("form.transport")}
          </span>
          <div className="inline-flex h-9 w-fit rounded-lg bg-muted p-0.5">
            {(["http", "stdio"] as const).map((kind) => {
              const active = draft.transport === kind;
              return (
                <button
                  key={kind}
                  type="button"
                  disabled={busy}
                  aria-pressed={active}
                  data-testid={`mcp-transport-${kind}`}
                  onClick={() => onPatch({ transport: kind })}
                  className={cn(
                    "rounded-md px-3 text-xs transition-colors",
                    active
                      ? "bg-card font-medium text-foreground ring-1 ring-line"
                      : "text-fg-muted hover:text-foreground"
                  )}
                >
                  {te(
                    kind === "http"
                      ? "mcp.transport.http"
                      : "mcp.transport.stdio"
                  )}
                </button>
              );
            })}
          </div>
        </div>
      </div>

      {draft.transport === "http" ? (
        <HttpTransportFields
          draft={draft}
          busy={busy}
          te={te}
          onPatch={onPatch}
        />
      ) : (
        <StdioTransportFields
          draft={draft}
          busy={busy}
          te={te}
          onPatch={onPatch}
        />
      )}

      <div className="grid items-center gap-3 border-t border-line pt-3 sm:grid-cols-2">
        <div className="flex flex-col gap-1">
          <label
            htmlFor="mcp-server-timeout"
            className="text-xs font-medium text-foreground"
          >
            {te("form.timeout")}
          </label>
          <Input
            id="mcp-server-timeout"
            data-testid="mcp-input-timeout"
            value={draft.timeoutText}
            disabled={busy}
            inputMode="decimal"
            onChange={(event) => onPatch({ timeoutText: event.target.value })}
            className="h-8 w-28 font-mono text-xs shadow-none"
          />
          <p className="text-[11px] text-fg-subtle">{te("form.timeoutHint")}</p>
        </div>

        <div className="flex items-center justify-between gap-3 rounded-lg border border-line bg-surface-2 px-3 py-2">
          <span className="text-xs font-medium text-foreground">
            {te("form.enabled")}
          </span>
          <Switch
            checked={draft.enabled}
            disabled={busy}
            aria-label={te("form.enabled")}
            onCheckedChange={(enabled) => onPatch({ enabled })}
          />
        </div>
      </div>
    </div>
  );
}
