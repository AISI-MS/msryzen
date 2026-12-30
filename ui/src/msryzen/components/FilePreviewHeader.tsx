"use client";

import React from "react";
import {
  ArrowLeft,
  Copy,
  Download,
  ExternalLink,
  FileText,
  Globe,
  Maximize2,
  Minimize2,
  RefreshCw,
  X,
} from "lucide-react";
import { Button } from "@/components/ui/button";
import { type MessageKey, useLocale } from "@/msryzen/i18n";
import { useWorkbenchMessages } from "@/msryzen/i18n/workbench-messages";
import { type PreviewKind, getFileName } from "@/msryzen/lib/file-preview";
import { formatWebUrlDisplay } from "@/msryzen/lib/web-preview";

const MODE_LABEL_KEY: Record<PreviewKind, MessageKey> = {
  table: "preview.mode.table",
  image: "preview.mode.image",
  markdown: "preview.mode.markdown",
  html: "preview.mode.html",
  web: "preview.mode.web",
  text: "preview.mode.text",
};

type FilePreviewHeaderProps = {
  filePath: string;
  kind: PreviewKind;
  canReveal: boolean;
  canCopy: boolean;
  isDirTarget: boolean;
  downloadUrl: string;
  isFullscreen: boolean;
  showBack?: boolean;
  onBack?: () => void;
  onRefresh?: () => void;
  onToggleFullscreen: () => void;
  onReveal: () => void;
  onCopy: () => void;
  onClose?: () => void;
};

function HeaderActionButtons(props: {
  filePath: string;
  isWeb: boolean;
  canReveal: boolean;
  canCopy: boolean;
  isDirTarget: boolean;
  downloadUrl: string;
  isFullscreen: boolean;
  onRefresh?: () => void;
  onToggleFullscreen: () => void;
  onReveal: () => void;
  onCopy: () => void;
  onClose?: () => void;
}) {
  const {
    filePath,
    isWeb,
    canReveal,
    canCopy,
    isDirTarget,
    downloadUrl,
    isFullscreen,
    onRefresh,
    onToggleFullscreen,
    onReveal,
    onCopy,
    onClose,
  } = props;
  const { t } = useLocale();
  const { tw } = useWorkbenchMessages();
  const btnCls = "h-7 w-7 shrink-0 text-muted-foreground hover:text-foreground";
  const fullscreenLabel = isFullscreen
    ? tw("preview.exitFullscreen")
    : tw("preview.fullscreen");

  return (
    <div className="flex shrink-0 items-center gap-0.5">
      {isWeb && onRefresh && (
        <Button
          type="button"
          variant="ghost"
          size="icon"
          className={btnCls}
          onClick={onRefresh}
          title={tw("webPreview.refresh")}
          aria-label={tw("webPreview.refresh")}
        >
          <RefreshCw className="h-3.5 w-3.5" />
        </Button>
      )}
      {isWeb && (
        <Button asChild variant="ghost" size="icon" className={btnCls}>
          <a
            href={filePath}
            target="_blank"
            rel="noopener noreferrer"
            title={tw("webPreview.openExternal")}
            aria-label={tw("webPreview.openExternal")}
          >
            <ExternalLink className="h-3.5 w-3.5" />
          </a>
        </Button>
      )}
      <Button
        type="button"
        variant="ghost"
        size="icon"
        className={btnCls}
        onClick={onToggleFullscreen}
        title={fullscreenLabel}
        aria-label={fullscreenLabel}
      >
        {isFullscreen ? (
          <Minimize2 className="h-3.5 w-3.5" />
        ) : (
          <Maximize2 className="h-3.5 w-3.5" />
        )}
      </Button>
      {!isWeb && canReveal && (
        <Button
          type="button"
          variant="ghost"
          size="icon"
          className={btnCls}
          onClick={onReveal}
          title={t("files.revealInFolder")}
          aria-label={t("files.revealInFolder")}
        >
          <ExternalLink className="h-3.5 w-3.5" />
        </Button>
      )}
      {canCopy && (
        <Button
          type="button"
          variant="ghost"
          size="icon"
          className={btnCls}
          onClick={onCopy}
          title={isWeb ? tw("webPreview.copyUrl") : t("preview.copy")}
          aria-label={isWeb ? tw("webPreview.copyUrl") : t("preview.copy")}
        >
          <Copy className="h-3.5 w-3.5" />
        </Button>
      )}
      {!isWeb && !isDirTarget && (
        <Button asChild variant="ghost" size="icon" className={btnCls}>
          <a
            href={downloadUrl}
            download={getFileName(filePath)}
            title={t("preview.download")}
            aria-label={t("preview.download")}
          >
            <Download className="h-3.5 w-3.5" />
          </a>
        </Button>
      )}
      {onClose && (
        <Button
          type="button"
          variant="ghost"
          size="icon"
          className={btnCls}
          onClick={onClose}
          title={tw("dock.closePreview")}
          aria-label={tw("dock.closePreview")}
        >
          <X className="h-3.5 w-3.5" />
        </Button>
      )}
    </div>
  );
}

export function FilePreviewHeader(props: FilePreviewHeaderProps) {
  const {
    filePath,
    kind,
    canReveal,
    canCopy,
    isDirTarget,
    downloadUrl,
    isFullscreen,
    showBack,
    onBack,
    onRefresh,
    onToggleFullscreen,
    onReveal,
    onCopy,
    onClose,
  } = props;
  const { t } = useLocale();
  const { tw } = useWorkbenchMessages();
  const btnCls = "h-7 w-7 shrink-0 text-muted-foreground hover:text-foreground";
  const isWeb = kind === "web";
  const headerTitle = isWeb
    ? formatWebUrlDisplay(filePath).shortTitle
    : getFileName(filePath);

  return (
    <div className="flex h-10 shrink-0 items-center justify-between gap-2 border-b border-line bg-card px-2.5">
      <div className="flex min-w-0 items-center gap-1.5">
        {!isFullscreen && showBack && onBack && (
          <Button
            type="button"
            variant="ghost"
            size="icon"
            className={btnCls}
            onClick={onBack}
            title={tw("dock.backToFiles")}
            aria-label={tw("dock.backToFiles")}
          >
            <ArrowLeft className="h-3.5 w-3.5" />
          </Button>
        )}
        {isWeb ? (
          <Globe className="h-3.5 w-3.5 shrink-0 text-muted-foreground" />
        ) : (
          <FileText className="h-3.5 w-3.5 shrink-0 text-muted-foreground" />
        )}
        <span
          className="truncate text-xs font-medium text-foreground"
          title={filePath}
        >
          {headerTitle}
        </span>
        <span className="shrink-0 rounded bg-muted px-1.5 py-0.5 text-[10px] text-muted-foreground">
          {t(MODE_LABEL_KEY[kind])}
        </span>
      </div>

      <HeaderActionButtons
        filePath={filePath}
        isWeb={isWeb}
        canReveal={canReveal}
        canCopy={canCopy}
        isDirTarget={isDirTarget}
        downloadUrl={downloadUrl}
        isFullscreen={isFullscreen}
        onRefresh={onRefresh}
        onToggleFullscreen={onToggleFullscreen}
        onReveal={onReveal}
        onCopy={onCopy}
        onClose={onClose}
      />
    </div>
  );
}
