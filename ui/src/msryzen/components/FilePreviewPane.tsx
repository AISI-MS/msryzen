"use client";

import React, { useEffect, useMemo, useState } from "react";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import {
  AlertTriangle,
  ListOrdered,
  Loader2,
  Maximize2,
  WrapText,
  ZoomIn,
  ZoomOut,
} from "lucide-react";
import { toast } from "sonner";
import { cn } from "@/lib/utils";
import {
  buildFileDownloadUrl,
  buildHtmlPreviewUrl,
} from "@/msryzen/api/client";
import { FilePreviewHeader } from "@/msryzen/components/FilePreviewHeader";
import { FilePreviewTable } from "@/msryzen/components/FilePreviewTable";
import { HtmlSandboxView, WebEmbedView } from "@/msryzen/components/WebEmbedView";
import { useDesktopReveal } from "@/msryzen/hooks/use-desktop-reveal";
import { useFilePreviewFetch } from "@/msryzen/hooks/use-file-preview-fetch";
import { useLocale } from "@/msryzen/i18n";
import { useWorkbenchMessages } from "@/msryzen/i18n/workbench-messages";
import {
  type PreviewKind,
  detectPreviewKind,
  formatBytes,
  getFileName,
  isHtmlReportDirName,
} from "@/msryzen/lib/file-preview";
import type { FilePreviewResponse } from "@/msryzen/types";

type FilePreviewPaneProps = {
  deploymentUrl: string;
  workspaceId: string | null;
  filePath: string | null;
  previewHint?: string | null;
  isActive?: boolean;
  showBack?: boolean;
  onBack?: () => void;
  onClose?: () => void;
};

const IMAGE_ZOOM_STEPS = [0.25, 0.5, 0.75, 1, 1.25, 1.5, 2, 3, 4];

const stepImageZoom = (current: number | null, delta: 1 | -1): number => {
  const base = current ?? 1;
  if (delta > 0) {
    return (
      IMAGE_ZOOM_STEPS.find((s) => s > base + 0.001) ??
      IMAGE_ZOOM_STEPS[IMAGE_ZOOM_STEPS.length - 1]
    );
  }
  return (
    [...IMAGE_ZOOM_STEPS].reverse().find((s) => s < base - 0.001) ??
    IMAGE_ZOOM_STEPS[0]
  );
};

function ToolbarToggle(props: {
  pressed: boolean;
  onClick: () => void;
  label: string;
  children: React.ReactNode;
}) {
  const { pressed, onClick, label, children } = props;
  return (
    <button
      type="button"
      aria-pressed={pressed}
      aria-label={label}
      title={label}
      onClick={onClick}
      className={cn(
        "inline-flex h-6 w-6 items-center justify-center rounded text-muted-foreground transition-colors hover:bg-hover hover:text-foreground",
        pressed && "bg-selected text-foreground"
      )}
    >
      {children}
    </button>
  );
}

function TruncationNotice(props: { preview: FilePreviewResponse }) {
  const { preview } = props;
  const { t } = useLocale();
  if (!preview.truncated) return null;
  return (
    <div className="mb-2 flex items-center gap-2 rounded-md border border-warning/40 bg-warning-soft px-3 py-1.5 text-xs text-warning">
      <AlertTriangle className="h-3.5 w-3.5 shrink-0" />
      <span>
        {t("preview.truncated", {
          returned: formatBytes(preview.returned_bytes),
          total: formatBytes(preview.total_bytes),
        })}
      </span>
    </div>
  );
}

function ImagePreviewView(props: { src: string; alt: string }) {
  const { src, alt } = props;
  const { t } = useLocale();
  const { tw } = useWorkbenchMessages();
  const [failed, setFailed] = useState(false);
  const [zoom, setZoom] = useState<number | null>(null);

  useEffect(() => {
    setFailed(false);
    setZoom(null);
  }, [src]);

  if (failed) {
    return (
      <div className="flex h-full items-center justify-center text-sm text-destructive">
        {t("preview.imageFailed")}
      </div>
    );
  }

  const isFit = zoom === null;
  const zoomLabel = isFit ? tw("preview.zoomFit") : `${Math.round(zoom * 100)}%`;

  return (
    <div className="flex h-full min-h-0 flex-col gap-2">
      <div className="flex h-8 shrink-0 items-center justify-between rounded-md border border-line bg-surface/60 px-2 text-xs">
        <span className="font-mono text-[11px] tabular-nums text-muted-foreground">
          {zoomLabel}
        </span>
        <div className="flex items-center gap-0.5">
          <button
            type="button"
            onClick={() => setZoom((prev) => stepImageZoom(prev, -1))}
            title={tw("preview.zoomOut")}
            aria-label={tw("preview.zoomOut")}
            className="inline-flex h-6 w-6 items-center justify-center rounded text-muted-foreground hover:bg-hover hover:text-foreground"
          >
            <ZoomOut className="h-3.5 w-3.5" />
          </button>
          <button
            type="button"
            onClick={() => setZoom(isFit ? 1 : null)}
            title={isFit ? tw("preview.zoomActual") : tw("preview.zoomFit")}
            aria-label={isFit ? tw("preview.zoomActual") : tw("preview.zoomFit")}
            className={cn(
              "inline-flex h-6 items-center gap-1 rounded px-1.5 text-[11px] text-muted-foreground hover:bg-hover hover:text-foreground",
              isFit && "bg-selected text-foreground"
            )}
          >
            <Maximize2 className="h-3 w-3" />
            <span>{isFit ? tw("preview.zoomFit") : "100%"}</span>
          </button>
          <button
            type="button"
            onClick={() => setZoom((prev) => stepImageZoom(prev, 1))}
            title={tw("preview.zoomIn")}
            aria-label={tw("preview.zoomIn")}
            className="inline-flex h-6 w-6 items-center justify-center rounded text-muted-foreground hover:bg-hover hover:text-foreground"
          >
            <ZoomIn className="h-3.5 w-3.5" />
          </button>
        </div>
      </div>

      {/* Use m-auto on the image instead of flex centering so zoomed images remain scrollable to top/left. */}
      <div className="flex min-h-0 flex-1 overflow-auto rounded-md border border-line bg-muted/20 p-4">
        <img
          src={src}
          alt={alt}
          onError={() => setFailed(true)}
          style={
            zoom !== null
              ? { width: `${Math.round(zoom * 100)}%`, maxWidth: "none" }
              : undefined
          }
          className={cn(
            "m-auto block",
            isFit && "max-h-full max-w-full object-contain"
          )}
        />
      </div>
    </div>
  );
}

function MarkdownPreviewView(props: { preview: FilePreviewResponse }) {
  const { preview } = props;
  const { t } = useLocale();
  if (!preview.content) {
    return (
      <div className="flex h-full items-center justify-center text-sm text-muted-foreground">
        {t("preview.empty")}
      </div>
    );
  }
  return (
    <div className="flex h-full min-h-0 flex-col">
      <TruncationNotice preview={preview} />
      <div className="min-h-0 flex-1 overflow-auto rounded-md border border-line bg-card px-5 py-4">
        <div className="prose prose-sm max-w-none break-words text-foreground dark:prose-invert [&_pre]:overflow-x-auto [&_pre]:rounded-lg [&_pre]:border [&_pre]:border-line [&_pre]:bg-surface-2 [&_pre]:text-foreground">
          <ReactMarkdown
            remarkPlugins={[remarkGfm]}
            components={{
              table({ children }) {
                return (
                  <div className="my-3 overflow-x-auto rounded-lg border border-line">
                    <table className="m-0 w-full border-collapse text-xs">
                      {children}
                    </table>
                  </div>
                );
              },
              th({ children }) {
                return (
                  <th className="border-b border-line bg-surface-2 px-3 py-2 text-left font-medium text-foreground">
                    {children}
                  </th>
                );
              },
              td({ children }) {
                return (
                  <td className="border-b border-line/60 px-3 py-1.5 text-secondary-foreground">
                    {children}
                  </td>
                );
              },
            }}
          >
            {preview.content}
          </ReactMarkdown>
        </div>
      </div>
    </div>
  );
}

function TextPreviewView(props: { preview: FilePreviewResponse }) {
  const { preview } = props;
  const { t } = useLocale();
  const { tw } = useWorkbenchMessages();
  const [lineNumbers, setLineNumbers] = useState(true);
  const [wordWrap, setWordWrap] = useState(true);

  const lines = useMemo(
    () => (preview.content ? preview.content.split(/\r?\n/) : []),
    [preview.content]
  );

  if (!preview.content) {
    return (
      <div className="flex h-full items-center justify-center text-sm text-muted-foreground">
        {t("preview.empty")}
      </div>
    );
  }

  const wrapCls = wordWrap
    ? "whitespace-pre-wrap break-words [overflow-wrap:anywhere]"
    : "whitespace-pre";

  return (
    <div className="flex h-full min-h-0 flex-col gap-2">
      <TruncationNotice preview={preview} />
      <div className="flex h-8 shrink-0 items-center justify-between rounded-md border border-line bg-surface/60 px-2.5 text-xs">
        <span className="font-mono text-[11px] tabular-nums text-muted-foreground">
          {tw("preview.linesCount", { count: lines.length })}
        </span>
        <div className="flex items-center gap-0.5">
          <ToolbarToggle
            pressed={lineNumbers}
            onClick={() => setLineNumbers((prev) => !prev)}
            label={tw("preview.lineNumbers")}
          >
            <ListOrdered className="h-3.5 w-3.5" />
          </ToolbarToggle>
          <ToolbarToggle
            pressed={wordWrap}
            onClick={() => setWordWrap((prev) => !prev)}
            label={tw("preview.wordWrap")}
          >
            <WrapText className="h-3.5 w-3.5" />
          </ToolbarToggle>
        </div>
      </div>

      <div className="min-h-0 flex-1 overflow-auto rounded-md border border-line bg-surface/50 font-mono text-xs leading-relaxed">
        {lineNumbers ? (
          <table className="w-full border-collapse">
            <tbody>
              {lines.map((line, idx) => (
                <tr key={idx}>
                  <td className="w-10 select-none border-r border-line/70 px-2 py-0.5 text-right align-top text-[11px] tabular-nums text-muted-foreground/70">
                    {idx + 1}
                  </td>
                  <td className={cn("px-3 py-0.5 text-foreground", wrapCls)}>
                    {line || " "}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        ) : (
          <pre className={cn("p-3 text-foreground", wrapCls)}>
            {preview.content}
          </pre>
        )}
      </div>
    </div>
  );
}

function PreviewBody(props: {
  kind: PreviewKind;
  deploymentUrl: string;
  workspaceId: string | null;
  filePath: string;
  reloadKey: number;
  loading: boolean;
  errorMessage: string | null;
  preview: FilePreviewResponse | null;
}) {
  const {
    kind,
    deploymentUrl,
    workspaceId,
    filePath,
    reloadKey,
    loading,
    errorMessage,
    preview,
  } = props;
  const { t } = useLocale();

  if (kind === "web") {
    return (
      <WebEmbedView
        url={filePath}
        reloadKey={reloadKey}
        deploymentUrl={deploymentUrl}
      />
    );
  }
  if (!workspaceId) return null;
  if (kind === "html") {
    return (
      <HtmlSandboxView
        src={buildHtmlPreviewUrl(deploymentUrl, workspaceId, filePath)}
        title={filePath}
      />
    );
  }
  if (kind === "image") {
    return (
      <ImagePreviewView
        src={buildFileDownloadUrl(deploymentUrl, workspaceId, filePath)}
        alt={getFileName(filePath)}
      />
    );
  }
  if (loading) {
    return (
      <div className="flex h-full items-center justify-center text-sm text-muted-foreground">
        <Loader2 className="mr-2 h-4 w-4 animate-spin" />
        {t("preview.loading")}
      </div>
    );
  }
  if (errorMessage) {
    return (
      <div className="flex h-full items-center justify-center p-4 text-center text-sm text-destructive">
        {errorMessage}
      </div>
    );
  }
  if (!preview) return null;
  if (preview.is_binary) {
    return (
      <div className="flex h-full items-center justify-center p-4 text-center text-sm text-muted-foreground">
        {t("preview.binary", { bytes: formatBytes(preview.total_bytes) })}
      </div>
    );
  }
  if (kind === "table") {
    return (
      <FilePreviewTable
        content={preview.content}
        filePath={filePath}
        truncated={preview.truncated}
        returnedBytes={preview.returned_bytes}
        totalBytes={preview.total_bytes}
      />
    );
  }
  if (kind === "markdown") return <MarkdownPreviewView preview={preview} />;
  return <TextPreviewView preview={preview} />;
}

const useFullscreenEscape = (
  isFullscreen: boolean,
  onExit: () => void
): void => {
  useEffect(() => {
    if (!isFullscreen) return;
    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key !== "Escape" || event.defaultPrevented) return;
      if (document.querySelector('[role="dialog"], [role="alertdialog"]')) {
        return;
      }
      event.preventDefault();
      onExit();
    };
    window.addEventListener("keydown", handleKeyDown);
    return () => window.removeEventListener("keydown", handleKeyDown);
  }, [isFullscreen, onExit]);
};

const TEXT_PREVIEW_KINDS = new Set<PreviewKind>(["table", "markdown", "text"]);

const resolveCopyText = (
  isWeb: boolean,
  filePath: string,
  preview: FilePreviewResponse | null
): string | null => {
  if (isWeb) return filePath;
  if (preview && !preview.is_binary && preview.content) return preview.content;
  return null;
};

const resolvePreviewMeta = (params: {
  kind: PreviewKind;
  filePath: string;
  deploymentUrl: string;
  workspaceId: string | null;
  preview: FilePreviewResponse | null;
}) => {
  const { kind, filePath, deploymentUrl, workspaceId, preview } = params;
  const isWeb = kind === "web";
  const isDirTarget =
    !isWeb && (filePath.endsWith("/") || isHtmlReportDirName(filePath));
  const downloadUrl =
    isWeb || !workspaceId
      ? ""
      : buildFileDownloadUrl(deploymentUrl, workspaceId, filePath);
  const copyText = resolveCopyText(isWeb, filePath, preview);
  return { isDirTarget, downloadUrl, copyText };
};

export function FilePreviewPane(props: FilePreviewPaneProps) {
  const {
    deploymentUrl,
    workspaceId,
    filePath,
    previewHint,
    isActive = true,
    showBack,
    onBack,
    onClose,
  } = props;
  const { t } = useLocale();
  const { tw } = useWorkbenchMessages();
  const { canReveal, revealPath } = useDesktopReveal(
    deploymentUrl,
    workspaceId
  );
  const [isFullscreen, setIsFullscreen] = useState(false);
  const [reloadKey, setReloadKey] = useState(0);

  useEffect(() => {
    if (!filePath || !isActive) setIsFullscreen(false);
  }, [filePath, isActive]);

  useFullscreenEscape(isFullscreen, () => setIsFullscreen(false));

  const kind: PreviewKind = filePath
    ? detectPreviewKind(filePath, previewHint)
    : "text";
  const { loading, errorMessage, preview } = useFilePreviewFetch({
    isActive,
    filePath,
    deploymentUrl,
    workspaceId,
    needsTextFetch: TEXT_PREVIEW_KINDS.has(kind),
  });

  if (!filePath || (kind !== "web" && !workspaceId)) {
    return (
      <div className="flex h-full items-center justify-center p-6 text-center text-xs text-muted-foreground">
        {tw("dock.selectFilePrompt")}
      </div>
    );
  }

  const { isDirTarget, downloadUrl, copyText } = resolvePreviewMeta({
    kind,
    filePath,
    deploymentUrl,
    workspaceId,
    preview,
  });

  const handleCopy = () => {
    if (!copyText) return;
    void navigator.clipboard.writeText(copyText);
    toast.success(kind === "web" ? tw("webPreview.copiedUrl") : t("preview.copied"));
  };

  const handleClose = onClose
    ? () => {
        setIsFullscreen(false);
        onClose();
      }
    : undefined;

  // Keep the same DOM subtree across fullscreen toggles so iframes, table filters,
  // and image zoom never unmount or reset.
  return (
    <div
      data-testid="file-preview-pane"
      data-fullscreen={isFullscreen ? "true" : "false"}
      className={cn(
        "flex min-h-0 flex-col bg-background",
        isFullscreen ? "fixed inset-0 z-50 h-screen w-screen" : "h-full"
      )}
    >
      <FilePreviewHeader
        filePath={filePath}
        kind={kind}
        canReveal={canReveal}
        canCopy={Boolean(copyText)}
        isDirTarget={isDirTarget}
        downloadUrl={downloadUrl}
        isFullscreen={isFullscreen}
        showBack={showBack}
        onBack={onBack}
        onRefresh={() => setReloadKey((prev) => prev + 1)}
        onToggleFullscreen={() => setIsFullscreen((prev) => !prev)}
        onReveal={() => revealPath(filePath)}
        onCopy={handleCopy}
        onClose={handleClose}
      />
      <div className="min-h-0 flex-1 overflow-hidden p-3">
        <PreviewBody
          kind={kind}
          deploymentUrl={deploymentUrl}
          workspaceId={workspaceId}
          filePath={filePath}
          reloadKey={reloadKey}
          loading={loading}
          errorMessage={errorMessage}
          preview={preview}
        />
      </div>
    </div>
  );
}
