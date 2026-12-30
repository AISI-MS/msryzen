"use client";

import React from "react";
import { ArrowUpRight, Globe, PanelRightOpen } from "lucide-react";
import { cn } from "@/lib/utils";
import { useWorkbenchMessages } from "@/msryzen/i18n/workbench-messages";
import type { WebLinkPreviewItem } from "@/msryzen/lib/web-preview";

type WebLinkCardProps = {
  item: WebLinkPreviewItem;
  embedded?: boolean;
  onPreview?: (url: string, previewHint?: string | null) => void;
};

const ACTION_BTN_CLASS =
  "inline-flex shrink-0 items-center gap-1.5 rounded-lg bg-blue-500/[0.09] px-2.5 py-1.5 text-xs font-medium text-blue-700 transition-colors hover:bg-blue-500/[0.16] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring dark:bg-blue-400/[0.14] dark:text-blue-300 dark:hover:bg-blue-400/[0.22]";

export function WebLinkInlineChip(props: {
  item: WebLinkPreviewItem;
  onPreview?: (url: string, previewHint?: string | null) => void;
}) {
  const { item, onPreview } = props;
  const { tw } = useWorkbenchMessages();

  if (!onPreview) {
    return (
      <a
        href={item.url}
        target="_blank"
        rel="noopener noreferrer"
        data-testid="web-link-chip"
        title={item.url}
        className="mx-0.5 inline-flex max-w-full items-center gap-1 rounded-md bg-blue-500/[0.08] px-1.5 py-px align-baseline text-[0.9em] font-medium text-blue-700 transition-colors hover:bg-blue-500/[0.15] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring dark:bg-blue-400/[0.12] dark:text-blue-300 dark:hover:bg-blue-400/[0.2]"
      >
        <Globe className="h-3 w-3 shrink-0 opacity-80" aria-hidden="true" />
        <span className="max-w-[200px] truncate">{item.title}</span>
        <ArrowUpRight className="h-3 w-3 shrink-0 opacity-70" aria-hidden="true" />
      </a>
    );
  }

  return (
    <span
      data-testid="web-link-chip"
      className="group/chip mx-0.5 inline-flex max-w-full items-baseline gap-0.5 align-baseline"
    >
      <button
        type="button"
        data-testid="web-link-chip-preview"
        onClick={() => onPreview(item.url, "web")}
        title={`${tw("webPreview.openInWorkbench")} · ${item.url}`}
        className="inline-flex min-w-0 cursor-pointer items-center gap-1 rounded-md bg-blue-500/[0.08] px-1.5 py-px text-[0.9em] font-medium text-blue-700 transition-colors hover:bg-blue-500/[0.16] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring dark:bg-blue-400/[0.12] dark:text-blue-300 dark:hover:bg-blue-400/[0.22]"
      >
        <Globe className="h-3 w-3 shrink-0 opacity-80" aria-hidden="true" />
        <span className="max-w-[200px] truncate">{item.title}</span>
      </button>
      <a
        href={item.url}
        target="_blank"
        rel="noopener noreferrer"
        data-testid="web-link-chip-open"
        title={`${tw("webPreview.openExternal")} · ${item.url}`}
        aria-label={tw("webPreview.openExternal")}
        className="inline-flex h-5 w-5 shrink-0 items-center justify-center self-center rounded text-fg-subtle opacity-70 transition-colors hover:bg-hover hover:text-foreground hover:opacity-100 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
      >
        <ArrowUpRight className="h-3 w-3" aria-hidden="true" />
      </a>
    </span>
  );
}

export function WebLinkCard(props: WebLinkCardProps) {
  const { item, embedded = false, onPreview } = props;
  const { tw } = useWorkbenchMessages();
  const metaParts = [...item.badges, item.subtitle].filter(Boolean);

  return (
    <div
      data-testid="web-link-card"
      className={cn(
        "flex w-full min-w-0 flex-col gap-2 text-left",
        embedded
          ? "rounded-md px-1.5 py-1 transition-colors hover:bg-hover/50"
          : "rounded-xl border border-line bg-card px-3.5 py-2.5 transition-colors hover:border-line-strong"
      )}
    >
      <div className="flex min-w-0 flex-wrap items-center gap-2.5">
        <span
          className={cn(
            "flex shrink-0 items-center justify-center rounded-lg bg-blue-500/[0.08] text-blue-600 dark:bg-blue-400/[0.12] dark:text-blue-300",
            embedded ? "size-7" : "size-8"
          )}
        >
          <Globe
            className={embedded ? "size-3.5" : "size-4"}
            strokeWidth={1.75}
            aria-hidden="true"
          />
        </span>

        <div className="min-w-0 flex-1">
          <span
            className={cn(
              "block truncate font-medium text-foreground",
              embedded ? "text-xs" : "text-[13.5px]"
            )}
            title={item.title}
          >
            {item.title}
          </span>
          <span
            className="mt-0.5 block truncate font-mono text-[11.5px] text-fg-muted"
            title={item.url}
          >
            {metaParts.join(" · ")}
          </span>
        </div>

        <div className="flex shrink-0 items-center gap-1">
          {onPreview && (
            <button
              type="button"
              data-testid="web-link-preview-btn"
              onClick={() => onPreview(item.url, "web")}
              className={ACTION_BTN_CLASS}
            >
              <PanelRightOpen className="size-3.5" aria-hidden="true" />
              <span>{tw("webPreview.openInWorkbench")}</span>
            </button>
          )}
          <a
            href={item.url}
            target="_blank"
            rel="noopener noreferrer"
            data-testid="web-link-open-btn"
            title={tw("webPreview.openExternal")}
            aria-label={tw("webPreview.openExternal")}
            className="inline-flex h-7 w-7 shrink-0 items-center justify-center rounded-lg text-fg-muted transition-colors hover:bg-hover hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
          >
            <ArrowUpRight className="size-3.5" aria-hidden="true" />
          </a>
        </div>
      </div>

      {item.views.length > 1 && onPreview && (
        <div className="flex flex-wrap items-center gap-1.5 pl-10">
          {item.views.map((view) => (
            <button
              key={view.url}
              type="button"
              onClick={() => onPreview(view.url, "web")}
              className="rounded-md bg-surface-2 px-2 py-0.5 font-mono text-[11px] text-fg-muted transition-colors hover:bg-hover hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
            >
              {view.label}
            </button>
          ))}
        </div>
      )}
    </div>
  );
}
