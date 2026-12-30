"use client";

import React from "react";
import { ArrowUpRight, FileCode2 } from "lucide-react";
import { useWorkbenchMessages } from "@/msryzen/i18n/workbench-messages";
import { getFileName } from "@/msryzen/lib/file-preview";

type ReportArtifactCardProps = {
  path: string;
  onOpen: (path: string, previewHint?: string | null) => void;
};

// Prominent full-width card for interactive HTML reports referenced in assistant
// replies, aligned with the legacy ArtifactCard visual hierarchy.
export function ReportArtifactCard(props: ReportArtifactCardProps) {
  const { path, onOpen } = props;
  const { tw } = useWorkbenchMessages();
  const title = getFileName(path);

  return (
    <button
      type="button"
      data-testid="report-artifact-card"
      onClick={() => onOpen(path, "html")}
      title={path}
      className="group/artifact flex w-full min-w-0 items-center gap-3 overflow-hidden rounded-xl border border-line bg-card p-3 text-left transition-all duration-150 hover:-translate-y-0.5 hover:border-line-strong hover:bg-hover focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
    >
      <span className="flex size-10 shrink-0 items-center justify-center rounded-lg bg-muted text-fg-muted transition-colors group-hover/artifact:text-foreground">
        <FileCode2 className="size-5" strokeWidth={1.6} aria-hidden="true" />
      </span>
      <div className="min-w-0 flex-1">
        <span className="block truncate text-[15px] font-medium text-foreground">
          {title}
        </span>
        <span className="mt-0.5 block truncate text-[13px] text-fg-muted">
          {tw("artifact.htmlReportType")} · {path}
        </span>
      </div>
      <span className="inline-flex shrink-0 items-center gap-1 rounded-lg border border-line bg-surface-2 px-2.5 py-1.5 text-xs font-medium text-foreground transition-colors group-hover/artifact:border-line-strong group-hover/artifact:bg-card">
        <span>{tw("artifact.openReport")}</span>
        <ArrowUpRight className="size-3.5" aria-hidden="true" />
      </span>
    </button>
  );
}
