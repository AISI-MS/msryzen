"use client";

import React, { useEffect, useState } from "react";
import { createPortal } from "react-dom";
import { Eye, EyeOff } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { cn } from "@/lib/utils";

export type SettingsStatusTone = "ok" | "warn" | "off" | "error";

const STATUS_TONE_CLASSES: Record<SettingsStatusTone, string> = {
  ok: "bg-success-soft text-success ring-success/25",
  warn: "bg-warning-soft text-warning ring-warning/30",
  off: "bg-muted text-fg-muted ring-line",
  error: "bg-danger-soft text-danger ring-danger/30",
};

export type StatusPillProps = {
  status: string;
  tone: SettingsStatusTone;
  label: string;
};

export function StatusPill(props: StatusPillProps) {
  const { status, tone, label } = props;
  return (
    <span
      data-status={status}
      className={cn(
        "inline-flex items-center rounded-full px-2 py-0.5 text-xs leading-4 whitespace-nowrap ring-1 ring-inset",
        STATUS_TONE_CLASSES[tone]
      )}
    >
      {label}
    </span>
  );
}

export type SettingsPageFrameProps = {
  title: string;
  toolbar?: React.ReactNode;
  children: React.ReactNode;
};

export function SettingsPageFrame(props: SettingsPageFrameProps) {
  const { title, toolbar, children } = props;
  return (
    <section
      aria-label={title}
      className="flex min-h-0 flex-1 flex-col gap-4"
    >
      <div className="flex flex-col gap-3 pr-8">
        <h2 className="text-[17px] font-semibold tracking-tight text-foreground">
          {title}
        </h2>
        {toolbar}
      </div>
      {children}
    </section>
  );
}

export type SettingsGroupProps = {
  title: string;
  hint?: string;
  children: React.ReactNode;
};

export function SettingsGroup(props: SettingsGroupProps) {
  const { title, hint, children } = props;
  return (
    <div className="flex flex-col gap-2">
      <div className="flex flex-col gap-0.5">
        <h3 className="text-xs font-medium text-fg-muted">{title}</h3>
        {hint && <p className="text-xs text-fg-subtle">{hint}</p>}
      </div>
      <div className="divide-y divide-line rounded-xl border border-line bg-card">
        {children}
      </div>
    </div>
  );
}

export type SettingsRowProps = {
  title: string;
  hint?: string;
  children: React.ReactNode;
};

export function SettingsRow(props: SettingsRowProps) {
  const { title, hint, children } = props;
  return (
    <div className="flex flex-wrap items-center justify-between gap-x-6 gap-y-3 px-4 py-3.5">
      <div className="flex min-w-0 flex-1 flex-col gap-0.5">
        <span className="text-[13px] font-medium text-foreground">{title}</span>
        {hint && <span className="text-xs text-fg-subtle">{hint}</span>}
      </div>
      {children}
    </div>
  );
}

export type EmptyStateProps = {
  children: React.ReactNode;
};

export function EmptyState(props: EmptyStateProps) {
  const { children } = props;
  return (
    <div className="py-12 text-center text-[13px] leading-relaxed text-fg-subtle">
      {children}
    </div>
  );
}

export type PasswordFieldProps = {
  id: string;
  value: string;
  placeholder: string;
  disabled?: boolean;
  showLabel: string;
  hideLabel: string;
  onChange: (value: string) => void;
};

export function PasswordField(props: PasswordFieldProps) {
  const {
    id,
    value,
    placeholder,
    disabled,
    showLabel,
    hideLabel,
    onChange,
  } = props;
  const [visible, setVisible] = useState(false);

  return (
    <div className="relative w-full">
      <Input
        id={id}
        type={visible ? "text" : "password"}
        autoComplete="new-password"
        disabled={disabled}
        value={value}
        placeholder={placeholder}
        onChange={(event) => onChange(event.target.value)}
        className="pr-10 shadow-none"
      />
      <Button
        type="button"
        variant="ghost"
        size="icon"
        disabled={disabled}
        aria-label={visible ? hideLabel : showLabel}
        title={visible ? hideLabel : showLabel}
        onClick={() => setVisible((prev) => !prev)}
        className="absolute right-0.5 top-0.5 h-8 w-8 text-fg-muted hover:bg-transparent hover:text-foreground"
      >
        {visible ? (
          <Eye className="h-4 w-4" aria-hidden />
        ) : (
          <EyeOff className="h-4 w-4" aria-hidden />
        )}
      </Button>
    </div>
  );
}

export type ConfirmModalProps = {
  title: string;
  message: string;
  confirmLabel: string;
  cancelLabel: string;
  busy?: boolean;
  destructive?: boolean;
  container?: HTMLElement | null;
  onConfirm: () => void;
  onCancel: () => void;
};

// Portaled inside the settings dialog container so Radix focus trapping stays intact.
export function ConfirmModal(props: ConfirmModalProps) {
  const {
    title,
    message,
    confirmLabel,
    cancelLabel,
    busy,
    destructive,
    container,
    onConfirm,
    onCancel,
  } = props;

  useEffect(() => {
    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key !== "Escape") return;
      if (event.isComposing || event.keyCode === 229) return;
      event.preventDefault();
      event.stopPropagation();
      if (!busy) onCancel();
    };
    window.addEventListener("keydown", handleKeyDown, true);
    return () => window.removeEventListener("keydown", handleKeyDown, true);
  }, [busy, onCancel]);

  const target =
    container ?? (typeof document !== "undefined" ? document.body : null);
  if (!target) return null;

  return createPortal(
    <div
      role="dialog"
      aria-modal="true"
      aria-label={title}
      data-testid="settings-confirm-modal"
      className="fixed inset-0 z-[70] flex items-center justify-center bg-black/50 p-4"
      onClick={(event) => {
        if (event.target === event.currentTarget && !busy) {
          onCancel();
        }
      }}
    >
      <div className="w-full max-w-md rounded-xl border border-line bg-card p-5 shadow-float">
        <h3 className="text-base font-semibold text-foreground">{title}</h3>
        <p className="mt-2 text-sm leading-relaxed text-fg-muted">{message}</p>
        <div className="mt-5 flex justify-end gap-2">
          <Button
            type="button"
            variant="outline"
            size="sm"
            disabled={busy}
            onClick={onCancel}
          >
            {cancelLabel}
          </Button>
          <Button
            type="button"
            variant={destructive ? "destructive" : "default"}
            size="sm"
            disabled={busy}
            data-testid="settings-confirm-submit"
            onClick={onConfirm}
          >
            {confirmLabel}
          </Button>
        </div>
      </div>
    </div>,
    target
  );
}
