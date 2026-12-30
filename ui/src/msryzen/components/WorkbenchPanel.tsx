"use client";

import React, { useEffect, useRef, useState } from "react";
import {
  FileText,
  FolderTree,
  GitBranch,
  Globe,
  SlidersHorizontal,
  X,
} from "lucide-react";
import { Button } from "@/components/ui/button";
import { cn } from "@/lib/utils";
import { FilePreviewPane } from "@/msryzen/components/FilePreviewPane";
import { LineagePanel } from "@/msryzen/components/LineagePanel";
import { StudyPanel } from "@/msryzen/components/StudyPanel";
import { WorkspaceFileTree } from "@/msryzen/components/WorkspaceFileTree";
import { useLocale } from "@/msryzen/i18n";
import { useWorkbenchMessages } from "@/msryzen/i18n/workbench-messages";
import { getFileName } from "@/msryzen/lib/file-preview";
import { formatWebUrlDisplay, isSafeHttpUrl } from "@/msryzen/lib/web-preview";
import type { RunHighlightOverlay, StudyRecord } from "@/msryzen/types";

export type WorkbenchTab = "lineage" | "study" | "files" | "preview";

export type PreviewTarget = {
  path: string;
  hint?: string | null;
};

const SPLIT_MIN_WIDTH_PX = 672;

type WorkbenchPanelProps = {
  activeTab: WorkbenchTab;
  onTabChange: (tab: WorkbenchTab) => void;
  isOpen?: boolean;
  deploymentUrl: string;
  workspaceId: string | null;
  threadId: string | null;
  focusRunId?: string | null;
  runHighlight?: RunHighlightOverlay | null;
  studies?: StudyRecord[];
  study?: StudyRecord | null;
  isStudyCancelling?: boolean;
  onSelectStudy?: (studyId: string) => void;
  onCancelStudy?: () => void;
  onLocateRun?: (runId: string) => void;
  onOpenExperienceSettings?: () => void;
  onClearFocusRun?: () => void;
  previewTarget?: PreviewTarget | null;
  fileTreeRefreshToken?: number;
  onPreviewFile: (path: string, previewHint?: string | null) => void;
  onSelectPreviewTarget?: (path: string, previewHint?: string | null) => void;
  onClearPreview?: () => void;
  onClose: () => void;
};

type TabDef = {
  id: WorkbenchTab;
  label: string;
  title?: string;
  icon: React.ComponentType<{ className?: string }>;
};

function WorkbenchTabBar(props: {
  tabs: TabDef[];
  activeTab: WorkbenchTab;
  onTabChange: (tab: WorkbenchTab) => void;
  onClose: () => void;
}) {
  const { tabs, activeTab, onTabChange, onClose } = props;
  const { t } = useLocale();
  const { tw } = useWorkbenchMessages();
  const stripRef = useRef<HTMLDivElement>(null);

  const handleKeyDown = (event: React.KeyboardEvent) => {
    if (event.key !== "ArrowLeft" && event.key !== "ArrowRight") return;
    event.preventDefault();
    const index = tabs.findIndex((tab) => tab.id === activeTab);
    if (index < 0) return;
    const delta = event.key === "ArrowRight" ? 1 : -1;
    const next = tabs[(index + delta + tabs.length) % tabs.length];
    onTabChange(next.id);
    stripRef.current
      ?.querySelector<HTMLButtonElement>(`[data-testid="ws-tab-${next.id}"]`)
      ?.focus();
  };

  return (
    <div className="flex h-11 shrink-0 items-stretch justify-between border-b border-line bg-card pr-1.5">
      <div
        ref={stripRef}
        role="tablist"
        aria-label={tw("dock.stripAria")}
        onKeyDown={handleKeyDown}
        className="flex min-w-0 flex-1 items-stretch gap-0.5 overflow-x-auto pl-1.5"
      >
        {tabs.map((tab) => {
          const selected = tab.id === activeTab;
          const Icon = tab.icon;
          return (
            <button
              key={tab.id}
              type="button"
              role="tab"
              aria-selected={selected}
              data-testid={`ws-tab-${tab.id}`}
              tabIndex={selected ? 0 : -1}
              title={tab.title ?? tab.label}
              onClick={() => onTabChange(tab.id)}
              className={cn(
                "relative inline-flex items-center gap-1.5 whitespace-nowrap border-b-2 px-3 text-xs transition-colors duration-150 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-ring",
                selected
                  ? "border-primary font-semibold text-foreground"
                  : "border-transparent text-muted-foreground hover:bg-hover hover:text-foreground"
              )}
            >
              <Icon className="h-3.5 w-3.5 shrink-0" />
              <span className="max-w-[140px] truncate">{tab.label}</span>
            </button>
          );
        })}
      </div>
      <Button
        type="button"
        variant="ghost"
        size="icon"
        data-testid="ws-dock-close"
        className="ml-1 h-7 w-7 shrink-0 self-center text-muted-foreground hover:text-foreground"
        onClick={onClose}
        aria-label={t("workbench.close")}
        title={t("workbench.close")}
      >
        <X className="h-4 w-4" />
      </Button>
    </div>
  );
}

function FilesAndPreviewView(props: {
  visible: boolean;
  isOpen: boolean;
  isPreviewTab: boolean;
  isWideDock: boolean;
  deploymentUrl: string;
  workspaceId: string | null;
  previewTarget: PreviewTarget | null;
  fileTreeRefreshToken?: number;
  onSelectFileFromTree: (path: string, hint?: string | null) => void;
  onBackToFiles: () => void;
  onClearPreview?: () => void;
}) {
  const {
    visible,
    isOpen,
    isPreviewTab,
    isWideDock,
    deploymentUrl,
    workspaceId,
    previewTarget,
    fileTreeRefreshToken,
    onSelectFileFromTree,
    onBackToFiles,
    onClearPreview,
  } = props;

  const hasPreview = Boolean(previewTarget);
  const isWebPreview = Boolean(
    previewTarget &&
      (previewTarget.hint === "web" || isSafeHttpUrl(previewTarget.path))
  );
  let treeClass = "flex flex-1";
  if (isPreviewTab) {
    treeClass = "hidden";
  } else if (hasPreview && isWideDock) {
    treeClass = "flex w-[240px] flex-none shrink-0 border-r border-line";
  }

  return (
    <div
      data-testid="ws-panel-files"
      hidden={!visible}
      className={cn(
        "min-h-0 flex-1 overflow-hidden",
        visible ? "flex" : "hidden"
      )}
    >
      <div className={cn("min-h-0 min-w-0 flex-col overflow-hidden", treeClass)}>
        <WorkspaceFileTree
          deploymentUrl={deploymentUrl}
          workspaceId={workspaceId}
          selectedPath={isWebPreview ? null : (previewTarget?.path ?? null)}
          refreshToken={fileTreeRefreshToken}
          onPreviewFile={onSelectFileFromTree}
        />
      </div>

      {previewTarget && (
        <div
          data-testid="ws-panel-preview"
          className={cn(
            "min-h-0 min-w-0 flex-1 flex-col overflow-hidden",
            isPreviewTab || isWideDock ? "flex" : "hidden"
          )}
        >
          <FilePreviewPane
            deploymentUrl={deploymentUrl}
            workspaceId={workspaceId}
            filePath={previewTarget.path}
            previewHint={previewTarget.hint}
            isActive={isOpen && visible}
            showBack={isPreviewTab}
            onBack={onBackToFiles}
            onClose={onClearPreview}
          />
        </div>
      )}
    </div>
  );
}

const buildWorkbenchTabs = (params: {
  hasStudy: boolean;
  previewTarget: PreviewTarget | null;
  t: ReturnType<typeof useLocale>["t"];
  tw: ReturnType<typeof useWorkbenchMessages>["tw"];
}): TabDef[] => {
  const { hasStudy, previewTarget, t, tw } = params;
  const tabs: TabDef[] = [
    { id: "lineage", label: t("workbench.tab.lineage"), icon: GitBranch },
  ];
  if (hasStudy) {
    tabs.push({
      id: "study",
      label: t("workbench.tab.study"),
      icon: SlidersHorizontal,
    });
  }
  tabs.push({
    id: "files",
    label: t("workbench.tab.files"),
    icon: FolderTree,
  });
  if (previewTarget) {
    const isWeb =
      previewTarget.hint === "web" || isSafeHttpUrl(previewTarget.path);
    const targetName = isWeb
      ? formatWebUrlDisplay(previewTarget.path).shortTitle
      : getFileName(previewTarget.path);
    tabs.push({
      id: "preview",
      label: tw("dock.tab.preview"),
      title: `${tw("dock.tab.preview")}: ${targetName}`,
      icon: isWeb ? Globe : FileText,
    });
  }
  return tabs;
};

export function WorkbenchPanel(props: WorkbenchPanelProps) {
  const {
    activeTab,
    onTabChange,
    isOpen = true,
    deploymentUrl,
    workspaceId,
    threadId,
    focusRunId,
    runHighlight,
    studies,
    study = null,
    isStudyCancelling = false,
    onSelectStudy,
    onCancelStudy,
    onLocateRun,
    onOpenExperienceSettings,
    onClearFocusRun,
    previewTarget = null,
    fileTreeRefreshToken,
    onPreviewFile,
    onSelectPreviewTarget,
    onClearPreview,
    onClose,
  } = props;
  const { t } = useLocale();
  const { tw } = useWorkbenchMessages();
  const panelRef = useRef<HTMLDivElement>(null);
  const [isWideDock, setIsWideDock] = useState(false);

  // Measure dock width via ResizeObserver instead of CSS @container so
  // container-type: inline-size does not trap position: fixed fullscreen previews.
  useEffect(() => {
    const el = panelRef.current;
    if (!el) return;
    const syncWidth = (width: number) => {
      setIsWideDock(width >= SPLIT_MIN_WIDTH_PX);
    };
    syncWidth(el.clientWidth);
    if (typeof ResizeObserver === "undefined") return;
    const observer = new ResizeObserver((entries) => {
      const width = entries[0]?.contentRect.width ?? el.clientWidth;
      syncWidth(width);
    });
    observer.observe(el);
    return () => observer.disconnect();
  }, []);

  const tabs = buildWorkbenchTabs({
    hasStudy: Boolean(study),
    previewTarget,
    t,
    tw,
  });

  const handleSelectFileFromTree = (path: string, hint?: string | null) => {
    const wide =
      isWideDock || (panelRef.current?.clientWidth ?? 0) >= SPLIT_MIN_WIDTH_PX;
    if (wide && onSelectPreviewTarget) {
      onSelectPreviewTarget(path, hint);
      return;
    }
    onPreviewFile(path, hint);
  };

  const lineageVisible = activeTab === "lineage";
  const studyVisible = activeTab === "study";
  const filesVisible = !lineageVisible && !studyVisible;
  const keyPrefix = threadId ?? "none";

  return (
    <div
      ref={panelRef}
      data-testid="ws-dock"
      className="flex h-full min-h-0 flex-col bg-background"
    >
      <WorkbenchTabBar
        tabs={tabs}
        activeTab={activeTab}
        onTabChange={onTabChange}
        onClose={onClose}
      />

      <div className="relative flex min-h-0 flex-1 flex-col overflow-hidden">
        {/* Keep-Alive wrappers preserve React Flow viewport and tree expansion across tab switches. */}
        <div
          key={`${keyPrefix}:lineage`}
          data-testid="ws-panel-lineage"
          hidden={!lineageVisible}
          className={cn(
            "min-h-0 flex-1 flex-col overflow-hidden",
            lineageVisible ? "flex" : "hidden"
          )}
        >
          <LineagePanel
            deploymentUrl={deploymentUrl}
            workspaceId={workspaceId}
            threadId={threadId}
            isActive={isOpen && lineageVisible}
            focusRunId={focusRunId}
            runHighlight={runHighlight}
            onClearFocusRun={onClearFocusRun}
            onPreviewFile={onPreviewFile}
          />
        </div>

        <div
          key={`${keyPrefix}:study`}
          data-testid="ws-panel-study"
          hidden={!studyVisible}
          className={cn(
            "min-h-0 flex-1 flex-col overflow-hidden",
            studyVisible ? "flex" : "hidden"
          )}
        >
          <StudyPanel
            key={study?.study_id ?? "none"}
            studies={studies}
            study={study}
            isCancelling={isStudyCancelling}
            onSelectStudy={onSelectStudy}
            onCancel={onCancelStudy}
            onLocateRun={onLocateRun}
            onOpenExperienceSettings={onOpenExperienceSettings}
          />
        </div>

        <FilesAndPreviewView
          key={`${keyPrefix}:files`}
          visible={filesVisible}
          isOpen={isOpen}
          isPreviewTab={activeTab === "preview"}
          isWideDock={isWideDock}
          deploymentUrl={deploymentUrl}
          workspaceId={workspaceId}
          previewTarget={previewTarget}
          fileTreeRefreshToken={fileTreeRefreshToken}
          onSelectFileFromTree={handleSelectFileFromTree}
          onBackToFiles={() => onTabChange("files")}
          onClearPreview={onClearPreview}
        />
      </div>
    </div>
  );
}
