"use client";

import React, { useEffect, useState } from "react";
import { createPortal } from "react-dom";
import useSWR from "swr";
import { ArrowUp, CornerDownLeft, FileText, Folder, X } from "lucide-react";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { fetchFolderListing } from "@/msryzen/api/client";
import { useLocale } from "@/msryzen/i18n";
import { useSettingsMessages } from "@/msryzen/i18n/settings-messages";
import type { FolderListing } from "@/msryzen/types";

export type FolderBrowserProps = {
  deploymentUrl: string;
  title?: string;
  initialPath?: string | null;
  container?: HTMLElement | null;
  onSelect: (path: string) => void;
  onCancel: () => void;
};

type FolderBrowserBodyProps = {
  data: FolderListing | undefined;
  error: unknown;
  pathInput: string;
  isVirtualRoot: boolean;
  canNavigateUp: boolean;
  onPathInputChange: (value: string) => void;
  onNavigate: (target: string | null) => void;
  onNavigateUp: () => void;
  onSelectCurrent: () => void;
  onCancel: () => void;
};

type FolderEntryListProps = {
  data: FolderListing | undefined;
  error: unknown;
  onNavigate: (target: string | null) => void;
};

function FolderEntryList(props: FolderEntryListProps) {
  const { data, error, onNavigate } = props;
  const { t } = useLocale();
  const files = data?.files ?? [];
  const hasFolders = (data?.folders.length ?? 0) > 0;
  const hasFiles = files.length > 0;

  return (
    <div
      data-testid="folder-browser-list"
      className="min-h-[8rem] max-h-72 flex-1 overflow-y-auto rounded-lg border border-line bg-card"
    >
      {Boolean(error) && (
        <p className="p-3 text-sm text-destructive">{String(error)}</p>
      )}
      {data && !hasFolders && !hasFiles && (
        <p className="p-3 text-sm text-muted-foreground">{t("folder.empty")}</p>
      )}
      {data?.folders.map((entry) => (
        <button
          key={entry.path}
          type="button"
          onClick={() => onNavigate(entry.path)}
          className="flex w-full items-center gap-2 px-3 py-2 text-left text-sm transition-colors hover:bg-hover"
        >
          <Folder
            className="h-4 w-4 shrink-0 text-muted-foreground"
            aria-hidden
          />
          <span className="truncate">{entry.name}</span>
        </button>
      ))}
      {hasFiles && (
        <div
          className={hasFolders ? "border-t border-line/70" : undefined}
          aria-label={t("folder.filesHint")}
        >
          {files.map((fileName) => (
            <div
              key={fileName}
              data-testid="folder-browser-file"
              className="flex select-none items-center gap-2 px-3 py-1.5 text-sm text-muted-foreground"
            >
              <FileText
                className="h-3.5 w-3.5 shrink-0 opacity-70"
                aria-hidden
              />
              <span className="truncate">{fileName}</span>
            </div>
          ))}
          {data?.files_truncated && (
            <p className="px-3 py-1.5 text-xs text-fg-subtle">
              {t("folder.filesTruncated")}
            </p>
          )}
        </div>
      )}
    </div>
  );
}

function FolderBrowserBody(props: FolderBrowserBodyProps) {
  const {
    data,
    error,
    pathInput,
    isVirtualRoot,
    canNavigateUp,
    onPathInputChange,
    onNavigate,
    onNavigateUp,
    onSelectCurrent,
    onCancel,
  } = props;
  const { t } = useLocale();
  const { ts } = useSettingsMessages();
  const pathLabel = data ? data.path || t("folder.virtualRoot") : "…";

  const handleSubmitPath = (event: React.FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    onNavigate(pathInput.trim());
  };

  return (
    <>
      <form
        onSubmit={handleSubmitPath}
        className="flex items-center gap-1.5"
      >
        <Button
          type="button"
          variant="outline"
          size="icon"
          className="h-8 w-8 shrink-0"
          disabled={!canNavigateUp}
          onClick={onNavigateUp}
          aria-label={t("folder.parentAria")}
        >
          <ArrowUp className="h-4 w-4" aria-hidden />
        </Button>
        <Input
          value={pathInput}
          onChange={(event) => onPathInputChange(event.target.value)}
          placeholder={ts("folder.pathPlaceholder")}
          aria-label={ts("folder.pathAria")}
          data-testid="folder-browser-path-input"
          className="h-8 flex-1 font-mono text-xs shadow-none"
        />
        <Button
          type="submit"
          variant="outline"
          size="sm"
          className="h-8 shrink-0 px-2.5 text-xs"
        >
          <CornerDownLeft className="h-3.5 w-3.5" aria-hidden />
          <span>{ts("folder.go")}</span>
        </Button>
      </form>

      <div
        className="truncate font-mono text-xs text-fg-subtle"
        title={pathLabel}
      >
        {pathLabel}
      </div>

      <FolderEntryList
        data={data}
        error={error}
        onNavigate={onNavigate}
      />

      <DialogFooter className="shrink-0">
        <Button
          type="button"
          variant="outline"
          onClick={onCancel}
        >
          {t("folder.cancel")}
        </Button>
        <Button
          type="button"
          disabled={!data || isVirtualRoot}
          data-testid="folder-browser-select"
          onClick={onSelectCurrent}
        >
          {t("folder.select")}
        </Button>
      </DialogFooter>
    </>
  );
}

type FolderBrowserPortalProps = {
  container: HTMLElement;
  heading: string;
  closeLabel: string;
  onCancel: () => void;
  children: React.ReactNode;
};

function FolderBrowserPortal(props: FolderBrowserPortalProps) {
  const { container, heading, closeLabel, onCancel, children } = props;
  return createPortal(
    <div
      role="dialog"
      aria-modal="true"
      aria-label={heading}
      data-testid="folder-browser-portal"
      className="fixed inset-0 z-[60] flex items-center justify-center bg-black/50 p-4"
      onClick={(event) => {
        if (event.target === event.currentTarget) onCancel();
      }}
    >
      <div className="flex max-h-full min-h-0 w-full max-w-lg flex-col gap-3 overflow-hidden rounded-xl border border-line bg-card p-5 shadow-float">
        <div className="flex items-center justify-between gap-2">
          <h3 className="text-base font-semibold text-foreground">{heading}</h3>
          <Button
            type="button"
            variant="ghost"
            size="icon"
            aria-label={closeLabel}
            onClick={onCancel}
            className="h-7 w-7 text-fg-muted hover:text-foreground"
          >
            <X className="h-4 w-4" aria-hidden />
          </Button>
        </div>
        {children}
      </div>
    </div>,
    container
  );
}

const resolveNextUpPath = (
  data: FolderListing | undefined,
  error: unknown,
  path: string | null
): { canNavigate: boolean; target: string | null } => {
  if (data !== undefined && data.parent !== null) {
    return { canNavigate: true, target: data.parent };
  }
  if (error && path !== null) {
    return { canNavigate: true, target: null };
  }
  return { canNavigate: false, target: null };
};

export function FolderBrowser(props: FolderBrowserProps) {
  const { deploymentUrl, title, initialPath, container, onSelect, onCancel } =
    props;
  const { t } = useLocale();
  const [path, setPath] = useState<string | null>(initialPath?.trim() || null);
  const [pathInput, setPathInput] = useState<string>(initialPath?.trim() || "");
  const { data, error } = useSWR(
    deploymentUrl ? ["folders", deploymentUrl, path] : null,
    ([, url, targetPath]) => fetchFolderListing(url, targetPath)
  );

  useEffect(() => {
    if (data?.path !== undefined) {
      setPathInput(data.path);
    }
  }, [data?.path]);

  // Capture Escape when portaled inside a parent Radix Dialog so only FolderBrowser closes.
  useEffect(() => {
    if (!container) return;
    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        event.stopPropagation();
        onCancel();
      }
    };
    window.addEventListener("keydown", handleKeyDown, true);
    return () => window.removeEventListener("keydown", handleKeyDown, true);
  }, [container, onCancel]);

  const isVirtualRoot = Boolean(
    data && (data.is_virtual_root || data.path === "")
  );
  const upState = resolveNextUpPath(data, error, path);
  const heading = title ?? t("folder.title");

  const body = (
    <FolderBrowserBody
      data={data}
      error={error}
      pathInput={pathInput}
      isVirtualRoot={isVirtualRoot}
      canNavigateUp={upState.canNavigate}
      onPathInputChange={setPathInput}
      onNavigate={setPath}
      onNavigateUp={() => {
        if (upState.canNavigate) setPath(upState.target);
      }}
      onSelectCurrent={() => {
        if (data && !isVirtualRoot) onSelect(data.path);
      }}
      onCancel={onCancel}
    />
  );

  if (container) {
    return (
      <FolderBrowserPortal
        container={container}
        heading={heading}
        closeLabel={t("common.close")}
        onCancel={onCancel}
      >
        {body}
      </FolderBrowserPortal>
    );
  }

  return (
    <Dialog
      open
      onOpenChange={(open) => !open && onCancel()}
    >
      <DialogContent className="flex max-h-[85dvh] max-w-lg flex-col overflow-hidden">
        <DialogHeader>
          <DialogTitle>{heading}</DialogTitle>
        </DialogHeader>
        {body}
      </DialogContent>
    </Dialog>
  );
}
