"use client";

import React from "react";
import { Check, Pencil, X } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Textarea } from "@/components/ui/textarea";
import { cn } from "@/lib/utils";
import { useLocale } from "@/msryzen/i18n";
import {
  type ToolMessageKey,
  useToolMessages,
} from "@/msryzen/i18n/tool-messages";
import type { NormalizedApprovalItem } from "@/msryzen/lib/hitl-protocol";
import {
  type ArgParseErrorCode,
  serializeArgDraft,
} from "@/msryzen/lib/tool-display";

const ERROR_MESSAGE_KEYS: Record<ArgParseErrorCode, ToolMessageKey> = {
  invalid_number: "hitl.argError.number",
  invalid_boolean: "hitl.argError.boolean",
  invalid_json: "hitl.argError.json",
};

const getArgRows = (value: unknown): number => {
  if (typeof value === "number" || typeof value === "boolean") return 1;
  if (typeof value === "string" && value.length < 100) return 2;
  return 4;
};

export type ToolApprovalArgsEditorProps = {
  originalArgs: Record<string, unknown>;
  drafts: Record<string, string>;
  errors?: Record<string, ArgParseErrorCode>;
  disabled?: boolean;
  onChange: (key: string, value: string) => void;
};

export function ToolApprovalArgsEditor(props: ToolApprovalArgsEditorProps) {
  const { originalArgs, drafts, errors, disabled, onChange } = props;
  const { tt } = useToolMessages();

  return (
    <div className="space-y-2.5 rounded-lg border border-line bg-surface-2 p-3">
      {Object.entries(originalArgs).map(([key, value]) => {
        const textVal = key in drafts ? drafts[key] : serializeArgDraft(value);
        const errorCode = errors?.[key];
        return (
          <div key={key}>
            <label className="mb-1 block font-mono text-xs font-medium text-foreground">
              {key}
            </label>
            <Textarea
              value={textVal}
              onChange={(e) => onChange(key, e.target.value)}
              aria-invalid={Boolean(errorCode)}
              className={cn(
                "bg-background font-mono text-xs",
                errorCode && "border-destructive focus-visible:ring-destructive"
              )}
              rows={getArgRows(value)}
              disabled={disabled}
            />
            {errorCode && (
              <p role="alert" className="mt-1 text-xs text-destructive">
                {tt(ERROR_MESSAGE_KEYS[errorCode])}
              </p>
            )}
          </div>
        );
      })}
    </div>
  );
}

export type SingleApprovalActionsProps = {
  item: NormalizedApprovalItem;
  mode: "review" | "edit" | "reject";
  isLoading?: boolean;
  onCancel: () => void;
  onStartEdit: () => void;
  onStartReject: () => void;
  onApprove: () => void;
  onSaveEdit: () => void;
  onConfirmReject: () => void;
};

export function SingleApprovalActions(props: SingleApprovalActionsProps) {
  const {
    item,
    mode,
    isLoading,
    onCancel,
    onStartEdit,
    onStartReject,
    onApprove,
    onSaveEdit,
    onConfirmReject,
  } = props;
  const { t } = useLocale();

  if (mode === "edit") {
    return (
      <>
        <Button type="button" variant="outline" size="sm" onClick={onCancel} disabled={isLoading}>
          {t("approvalDialog.cancel")}
        </Button>
        <Button type="button" variant="default" size="sm" disabled={isLoading} onClick={onSaveEdit}>
          <Check className="h-3.5 w-3.5" />
          {isLoading ? t("approvalDialog.saving") : t("approvalDialog.saveAndApprove")}
        </Button>
      </>
    );
  }

  if (mode === "reject") {
    return (
      <>
        <Button type="button" variant="outline" size="sm" onClick={onCancel} disabled={isLoading}>
          {t("approvalDialog.cancel")}
        </Button>
        <Button type="button" variant="destructive" size="sm" disabled={isLoading} onClick={onConfirmReject}>
          {isLoading ? t("approvalDialog.rejecting") : t("approvalDialog.confirmReject")}
        </Button>
      </>
    );
  }

  return (
    <>
      {item.allowedDecisions.includes("reject") && (
        <Button
          type="button"
          variant="outline"
          size="sm"
          onClick={onStartReject}
          disabled={isLoading}
          className="border-line text-destructive hover:bg-danger-soft"
        >
          <X className="h-3.5 w-3.5" />
          {t("approvalDialog.reject")}
        </Button>
      )}
      {item.allowedDecisions.includes("edit") && (
        <Button type="button" variant="outline" size="sm" disabled={isLoading} onClick={onStartEdit}>
          <Pencil className="h-3.5 w-3.5" />
          {t("approvalDialog.edit")}
        </Button>
      )}
      {item.allowedDecisions.includes("approve") && (
        <Button
          type="button"
          variant="default"
          size="sm"
          data-testid="approval-approve"
          disabled={isLoading}
          onClick={onApprove}
        >
          <Check className="h-3.5 w-3.5" />
          {isLoading ? t("approvalDialog.approving") : t("approvalDialog.approve")}
        </Button>
      )}
    </>
  );
}
