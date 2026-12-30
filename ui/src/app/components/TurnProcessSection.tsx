"use client";

import React, { useState } from "react";
import { ChevronRight, CircleCheckBigIcon } from "lucide-react";
import { cn } from "@/lib/utils";
import { useToolMessages } from "@/msryzen/i18n/tool-messages";

export type TurnProcessSectionProps = {
  phaseCount: number;
  stepCount: number;
  runToolNames: string[];
  children: React.ReactNode;
};

export function TurnProcessSection(props: TurnProcessSectionProps) {
  const { phaseCount, stepCount, runToolNames, children } = props;
  const { locale, tt } = useToolMessages();
  const [open, setOpen] = useState(false);

  const sep = locale === "zh" ? "、" : ", ";
  const summaryLabel =
    runToolNames.length > 0
      ? tt("turnProcess.summaryWithTools", {
          phases: phaseCount,
          steps: stepCount,
          tools: runToolNames.join(sep),
        })
      : tt("turnProcess.summary", {
          phases: phaseCount,
          steps: stepCount,
        });

  return (
    <div data-testid="turn-process-section" className="mt-4 w-full min-w-0">
      <button
        type="button"
        data-testid="turn-process-toggle"
        onClick={() => setOpen((prev) => !prev)}
        aria-expanded={open}
        title={open ? tt("turnProcess.collapse") : tt("turnProcess.expand")}
        className="-mx-1.5 flex w-[calc(100%+0.75rem)] min-w-0 items-center gap-2 rounded-md px-1.5 py-1 text-left text-xs text-fg-muted transition-colors duration-150 hover:bg-hover hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
      >
        <CircleCheckBigIcon
          aria-hidden="true"
          className="h-3.5 w-3.5 shrink-0 text-success/75"
        />
        <span className="min-w-0 flex-1 truncate">{summaryLabel}</span>
        <ChevronRight
          aria-hidden="true"
          strokeWidth={1.75}
          className={cn(
            "h-3.5 w-3.5 shrink-0 text-muted-foreground transition-transform duration-150 motion-reduce:transition-none",
            open && "rotate-90"
          )}
        />
      </button>
      {open && (
        <div
          data-testid="turn-process-body"
          className="mt-2 mb-3 border-l-2 border-line pl-3.5"
        >
          {children}
        </div>
      )}
    </div>
  );
}
