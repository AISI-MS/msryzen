"use client";

import React, { useState } from "react";
import { ShieldAlert, ShieldCheck, ShieldOff } from "lucide-react";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
} from "@/components/ui/select";
import {
  Tooltip,
  TooltipContent,
  TooltipTrigger,
} from "@/components/ui/tooltip";
import { useLocale } from "@/msryzen/i18n";
import {
  getApprovalOptions,
  hasConfirmedYolo,
  isApprovalMode,
  markYoloConfirmed,
} from "@/msryzen/lib/approval";
import type { ApprovalMode } from "@/msryzen/types";

type ApprovalModePickerProps = {
  mode: ApprovalMode;
  onChange: (mode: ApprovalMode) => void;
  locked: boolean;
  lockReason?: string;
};

const renderModeIcon = (mode: ApprovalMode) => {
  if (mode === "ask") return <ShieldAlert className="h-3.5 w-3.5 shrink-0" />;
  if (mode === "yolo") {
    return <ShieldOff className="h-3.5 w-3.5 shrink-0 text-warning" />;
  }
  return <ShieldCheck className="h-3.5 w-3.5 shrink-0" />;
};

// Composer chip for selecting the 3-tier HITL approval mode; locked during pending interrupts
// because HumanInTheLoopMiddleware re-evaluates its `when` predicate on resume.
export function ApprovalModePicker(props: ApprovalModePickerProps) {
  const { mode, onChange, locked, lockReason } = props;
  const { t } = useLocale();
  const [confirmOpen, setConfirmOpen] = useState(false);
  const options = getApprovalOptions(t);
  const current = options.find((opt) => opt.value === mode) ?? options[1];

  const handleSelect = (value: string) => {
    if (!isApprovalMode(value) || value === mode) return;
    if (value === "yolo" && !hasConfirmedYolo()) {
      setConfirmOpen(true);
      return;
    }
    onChange(value);
  };

  const handleConfirmYolo = () => {
    markYoloConfirmed();
    setConfirmOpen(false);
    onChange("yolo");
  };

  const selectNode = (
    <Select
      value={mode}
      onValueChange={handleSelect}
      disabled={locked}
    >
      <SelectTrigger
        className={
          mode === "yolo"
            ? "h-8 w-auto gap-1.5 rounded-full border border-warning/40 bg-warning-soft px-3 text-xs font-medium text-warning shadow-none transition-colors hover:bg-hover"
            : "h-8 w-auto gap-1.5 rounded-full border border-line bg-surface-2/70 px-3 text-xs font-medium text-foreground shadow-none transition-colors hover:bg-hover"
        }
        aria-label={t("approval.ariaLabel")}
      >
        {renderModeIcon(mode)}
        <span>{current.label}</span>
      </SelectTrigger>
      <SelectContent align="start">
        {options.map((opt) => (
          <SelectItem
            key={opt.value}
            value={opt.value}
          >
            <div className="flex flex-col">
              <span>{opt.label}</span>
              <span className="text-xs text-muted-foreground">
                {opt.description}
              </span>
            </div>
          </SelectItem>
        ))}
      </SelectContent>
    </Select>
  );

  return (
    <>
      {locked ? (
        <Tooltip>
          <TooltipTrigger asChild>
            <span className="inline-flex">{selectNode}</span>
          </TooltipTrigger>
          <TooltipContent side="top">
            {lockReason ?? t("approval.lock.interrupt")}
          </TooltipContent>
        </Tooltip>
      ) : (
        selectNode
      )}

      <Dialog
        open={confirmOpen}
        onOpenChange={setConfirmOpen}
      >
        <DialogContent>
          <DialogHeader>
            <DialogTitle>{t("approval.yoloDialog.title")}</DialogTitle>
            <DialogDescription>
              {t("approval.yoloDialog.description")}
            </DialogDescription>
          </DialogHeader>
          <DialogFooter>
            <Button
              type="button"
              variant="outline"
              onClick={() => setConfirmOpen(false)}
            >
              {t("approval.yoloDialog.cancel")}
            </Button>
            <Button
              type="button"
              variant="destructive"
              onClick={handleConfirmYolo}
            >
              {t("approval.yoloDialog.confirm")}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </>
  );
}
