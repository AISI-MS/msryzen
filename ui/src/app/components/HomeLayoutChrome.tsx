"use client";

import React from "react";
import { PanelLeftOpen, PanelRight, Settings, SlidersHorizontal, SquarePen } from "lucide-react";
import { Button } from "@/components/ui/button";
import {
  Sheet,
  SheetContent,
  SheetDescription,
  SheetTitle,
} from "@/components/ui/sheet";
import { cn } from "@/lib/utils";
import { useLocale } from "@/msryzen/i18n";

export type HeaderStudyStatus = {
  running: boolean;
  label: string;
  onOpen: () => void;
};

export type TopAppHeaderProps = {
  sidebarOpen: boolean;
  workbenchOpen: boolean;
  interruptCount: number;
  hasThreadId: boolean;
  studyStatus?: HeaderStudyStatus | null;
  onOpenSidebar: () => void;
  onNewThread: () => void;
  onOpenSettings: () => void;
  onOpenWorkbench: () => void;
};

export function TopAppHeader(props: TopAppHeaderProps) {
  const {
    sidebarOpen,
    workbenchOpen,
    interruptCount,
    hasThreadId,
    studyStatus = null,
    onOpenSidebar,
    onNewThread,
    onOpenSettings,
    onOpenWorkbench,
  } = props;
  const { t } = useLocale();
  const iconCls = "h-8 w-8 text-muted-foreground hover:text-foreground";

  return (
    <header className="flex h-12 shrink-0 items-center justify-between px-3">
      <div className="flex items-center gap-1">
        {!sidebarOpen && (
          <>
            <Button
              type="button"
              variant="ghost"
              size="icon"
              className={cn("relative", iconCls)}
              onClick={onOpenSidebar}
              aria-label={t("sidebar.show")}
              title={t("sidebar.show")}
            >
              <PanelLeftOpen className="h-4 w-4" />
              {interruptCount > 0 && (
                <span className="absolute right-1.5 top-1.5 h-2 w-2 rounded-full bg-warning" />
              )}
            </Button>
            <Button
              type="button"
              variant="ghost"
              size="icon"
              className={iconCls}
              onClick={onNewThread}
              disabled={!hasThreadId}
              aria-label={t("header.newThread")}
              title={t("header.newThread")}
            >
              <SquarePen className="h-4 w-4" />
            </Button>
          </>
        )}
      </div>
      <div className="flex items-center gap-1">
        {studyStatus && !workbenchOpen && (
          <Button
            type="button"
            variant="ghost"
            size="sm"
            data-testid="header-study-button"
            onClick={studyStatus.onOpen}
            className="h-7 gap-1.5 rounded-full border border-line px-2.5 text-xs font-medium text-foreground hover:bg-hover"
          >
            {studyStatus.running ? (
              <span
                className="h-1.5 w-1.5 rounded-full bg-teal-600 animate-pulse dark:bg-teal-400"
                aria-hidden
              />
            ) : (
              <SlidersHorizontal className="h-3.5 w-3.5 text-fg-muted" aria-hidden />
            )}
            <span>{studyStatus.label}</span>
          </Button>
        )}
        {!sidebarOpen && (
          <Button
            type="button"
            variant="ghost"
            size="icon"
            className={iconCls}
            onClick={onOpenSettings}
            aria-label={t("settings.title")}
            title={t("settings.title")}
          >
            <Settings className="h-4 w-4" />
          </Button>
        )}
        {!workbenchOpen && (
          <Button
            type="button"
            variant="ghost"
            size="icon"
            className={iconCls}
            onClick={onOpenWorkbench}
            aria-label={t("workbench.open")}
            title={t("workbench.open")}
          >
            <PanelRight className="h-4 w-4" />
          </Button>
        )}
      </div>
    </header>
  );
}

export type SidebarHostProps = {
  isDesktop: boolean;
  desktopSidebarOpen: boolean;
  mobileSheetOpen: boolean;
  onMobileOpenChange: (open: boolean) => void;
  children: React.ReactNode;
};

export function SidebarHost(props: SidebarHostProps) {
  const {
    isDesktop,
    desktopSidebarOpen,
    mobileSheetOpen,
    onMobileOpenChange,
    children,
  } = props;
  const { t } = useLocale();
  if (isDesktop) {
    if (!desktopSidebarOpen) return null;
    return (
      <aside className="relative h-full w-[15.5rem] shrink-0 border-r border-sidebar-border bg-sidebar">
        {children}
      </aside>
    );
  }
  return (
    <Sheet open={mobileSheetOpen} onOpenChange={onMobileOpenChange}>
      <SheetContent
        side="left"
        showCloseButton={false}
        className="w-[15.5rem] max-w-[85vw] bg-sidebar p-0"
      >
        <SheetTitle className="sr-only">{t("header.brand")}</SheetTitle>
        <SheetDescription className="sr-only">
          {t("sidebar.projects")}
        </SheetDescription>
        <div className="relative h-full w-full">{children}</div>
      </SheetContent>
    </Sheet>
  );
}

export type WorkbenchDockHostProps = {
  open: boolean;
  isInlineDock: boolean;
  dockWidthStyle: string;
  isResizingDock: boolean;
  onResizeStart: (event: React.PointerEvent<HTMLDivElement>) => void;
  onClose: () => void;
  children: React.ReactNode;
};

export function WorkbenchDockHost(props: WorkbenchDockHostProps) {
  const {
    open,
    isInlineDock,
    dockWidthStyle,
    isResizingDock,
    onResizeStart,
    onClose,
    children,
  } = props;
  if (!open) return null;
  if (isInlineDock) {
    return (
      <aside
        style={{ width: dockWidthStyle }}
        className="relative flex h-full min-w-[22.5rem] shrink-0 flex-col border-l border-line bg-background"
      >
        <div
          role="separator"
          aria-orientation="vertical"
          onPointerDown={onResizeStart}
          className="absolute inset-y-0 -left-1 z-20 w-2 cursor-col-resize touch-none transition-colors hover:bg-ring/15"
        />
        <div
          className={cn(
            "flex min-h-0 flex-1 flex-col overflow-hidden",
            isResizingDock && "pointer-events-none"
          )}
        >
          {children}
        </div>
      </aside>
    );
  }
  return (
    <>
      <div
        className="fixed inset-0 z-30 bg-black/25"
        onClick={onClose}
        aria-hidden="true"
      />
      <aside className="fixed inset-y-0 left-[5.5rem] right-0 z-40 flex flex-col border-l border-line bg-background shadow-float">
        {children}
      </aside>
    </>
  );
}
