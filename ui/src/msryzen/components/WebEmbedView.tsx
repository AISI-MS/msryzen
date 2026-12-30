"use client";

import React from "react";
import { ExternalLink } from "lucide-react";
import { useWorkbenchMessages } from "@/msryzen/i18n/workbench-messages";
import {
  decodeUrlPathname,
  isAppFilesHttpUrl,
  isSafeHttpUrl,
} from "@/msryzen/lib/web-preview";

type WebEmbedViewProps = {
  url: string;
  reloadKey: number;
  deploymentUrl?: string | null;
};

// Renders untrusted local HTML reports in an opaque-origin sandbox.
export function HtmlSandboxView(props: { src: string; title: string }) {
  const { src, title } = props;
  return (
    <div className="flex h-full min-h-0 flex-col">
      {/* Strictly omit allow-same-origin so untrusted reports keep an opaque origin. */}
      <iframe
        sandbox="allow-scripts"
        src={src}
        title={title}
        className="min-h-0 w-full flex-1 rounded-md border border-line bg-white"
      />
    </div>
  );
}

// Renders a live HTTP(S) web app (e.g. local visualization server) without
// stripping same-origin API access, distinct from untrusted local HTML sandboxes.
export function WebEmbedView(props: WebEmbedViewProps) {
  const { url, reloadKey, deploymentUrl } = props;
  const { tw } = useWorkbenchMessages();

  if (!isSafeHttpUrl(url)) return null;
  // Never render app-origin /files/* in an unsandboxed iframe; isolate HTML reports via HtmlSandboxView.
  if (isAppFilesHttpUrl(url, deploymentUrl)) {
    const decodedPath = decodeUrlPathname(url);
    if (
      decodedPath !== null &&
      (decodedPath === "/files/html" || decodedPath.startsWith("/files/html/"))
    ) {
      return <HtmlSandboxView src={url} title={url} />;
    }
    return null;
  }

  return (
    <div
      data-testid="web-embed-view"
      className="flex h-full min-h-0 flex-col gap-1.5"
    >
      <div className="flex shrink-0 items-center justify-between gap-2 rounded-md border border-line bg-surface/60 px-2.5 py-1 text-[11px] text-fg-muted">
        <span className="truncate font-mono" title={url}>
          {url}
        </span>
        <a
          href={url}
          target="_blank"
          rel="noopener noreferrer"
          title={tw("webPreview.embedHint")}
          className="inline-flex shrink-0 items-center gap-1 text-foreground underline-offset-2 hover:underline"
        >
          <span>{tw("webPreview.openExternal")}</span>
          <ExternalLink className="h-3 w-3" aria-hidden="true" />
        </a>
      </div>
      <iframe
        key={`${url}:${reloadKey}`}
        data-testid="web-preview-iframe"
        src={url}
        title={url}
        allow="fullscreen"
        referrerPolicy="no-referrer"
        className="min-h-0 w-full flex-1 rounded-md border border-line bg-white"
      />
    </div>
  );
}
