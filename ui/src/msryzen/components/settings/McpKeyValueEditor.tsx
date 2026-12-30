"use client";

import React from "react";
import { Plus, Trash2 } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import type { ExtensionsTranslator } from "@/msryzen/i18n/extensions-messages";
import type { SecretRowDraft } from "@/msryzen/lib/mcp-json-import";
import { createEmptySecretRow } from "./mcp-form-helpers";

export type McpKeyValueEditorProps = {
  label: string;
  rows: SecretRowDraft[];
  disabled?: boolean;
  te: ExtensionsTranslator;
  onChange: (nextRows: SecretRowDraft[]) => void;
};

export function McpKeyValueEditor(props: McpKeyValueEditorProps) {
  const { label, rows, disabled, te, onChange } = props;

  const updateRow = (
    id: string,
    field: "key" | "value",
    nextVal: string
  ) => {
    onChange(
      rows.map((row) => {
        if (row.id !== id) return row;
        const isSaved = field === "key" ? false : row.isSaved;
        return { ...row, [field]: nextVal, isSaved };
      })
    );
  };

  const removeRow = (id: string) => {
    onChange(rows.filter((row) => row.id !== id));
  };

  const addRow = () => {
    onChange([...rows, createEmptySecretRow()]);
  };

  return (
    <div className="flex flex-col gap-2">
      <div className="flex items-center justify-between gap-2">
        <span className="text-xs font-medium text-foreground">{label}</span>
        <Button
          type="button"
          variant="outline"
          size="sm"
          disabled={disabled}
          onClick={addRow}
          className="h-7 px-2 text-xs"
        >
          <Plus className="h-3.5 w-3.5" aria-hidden />
          <span>{te("form.kvAdd")}</span>
        </Button>
      </div>

      {rows.length === 0 ? (
        <p className="text-xs text-fg-subtle">{te("form.kvEmpty")}</p>
      ) : (
        <div className="flex flex-col gap-1.5">
          {rows.map((row) => (
            <div key={row.id} className="flex items-center gap-1.5">
              <Input
                value={row.key}
                disabled={disabled}
                placeholder={te("form.kvKeyPlaceholder")}
                aria-label={te("form.kvKeyPlaceholder")}
                onChange={(event) =>
                  updateRow(row.id, "key", event.target.value)
                }
                className="h-8 flex-1 font-mono text-xs shadow-none"
              />
              <Input
                type={row.isSaved ? "password" : "text"}
                autoComplete="new-password"
                value={row.value}
                disabled={disabled}
                placeholder={
                  row.isSaved
                    ? te("form.kvSavedPlaceholder")
                    : te("form.kvValuePlaceholder")
                }
                aria-label={te("form.kvValuePlaceholder")}
                onChange={(event) =>
                  updateRow(row.id, "value", event.target.value)
                }
                className="h-8 flex-1 font-mono text-xs shadow-none"
              />
              <Button
                type="button"
                variant="ghost"
                size="icon"
                disabled={disabled}
                aria-label={te("form.kvRemove")}
                title={te("form.kvRemove")}
                onClick={() => removeRow(row.id)}
                className="h-8 w-8 shrink-0 text-fg-muted hover:text-destructive"
              >
                <Trash2 className="h-3.5 w-3.5" aria-hidden />
              </Button>
            </div>
          ))}
        </div>
      )}
    </div>
  );
}
