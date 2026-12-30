"use client";

import React, { useState, useEffect, useCallback, useMemo, useRef, Suspense } from "react";
import { useQueryState } from "nuqs";
import { CONFIG_UPDATED_EVENT, getConfig, type StandaloneConfig } from "@/lib/config";
import { Assistant } from "@langchain/langgraph-sdk";
import { ClientProvider, useClient } from "@/providers/ClientProvider";
import { OnboardingWizard } from "@/msryzen/components/OnboardingWizard";
import { SettingsModal, type SettingsSectionId } from "@/msryzen/components/SettingsModal";
import { isStudyPhaseRunning, useThreadStudy } from "@/msryzen/hooks/use-thread-study";
import { useStudyMessages } from "@/msryzen/i18n/study-messages";
import { WorkbenchPanel, type PreviewTarget, type WorkbenchTab } from "@/msryzen/components/WorkbenchPanel";
import { ProjectSidebar } from "@/msryzen/components/ProjectSidebar";
import { useLocale } from "@/msryzen/i18n";
import { useThreads } from "@/app/hooks/useThreads";
import { ChatProvider } from "@/providers/ChatProvider";
import { ChatInterface } from "@/app/components/ChatInterface";
import {
  SidebarHost,
  TopAppHeader,
  WorkbenchDockHost,
} from "@/app/components/HomeLayoutChrome";

const THREAD_PAGE_SIZE = 50;
const DESKTOP_BREAKPOINT = 1024;
const INLINE_DOCK_MIN_VIEWPORT = 900;
const SIDEBAR_WIDTH_PX = 248;
const CHAT_MIN_WIDTH_PX = 520;
const DOCK_MIN_WIDTH_PX = 360;
const DOCK_DEFAULT_FRAC = 0.5;
const DOCK_FRAC_MIN = 0.2;
const DOCK_FRAC_MAX = 0.9;
const DOCK_FRAC_STORAGE_KEY = "msryzen:dock-frac";

const FALLBACK_CONFIG: StandaloneConfig = {
  deploymentUrl: "",
  assistantId: "deepagent",
};

const readStoredDockFrac = (): number | null => {
  if (typeof window === "undefined") return null;
  try {
    const raw = window.sessionStorage.getItem(DOCK_FRAC_STORAGE_KEY);
    if (!raw) return null;
    const parsed = Number.parseFloat(raw);
    if (!Number.isFinite(parsed) || parsed <= 0) return null;
    return Math.min(DOCK_FRAC_MAX, Math.max(DOCK_FRAC_MIN, parsed));
  } catch {
    return null;
  }
};

const resolveWorkbenchTab = (
  lineageParam: string | null,
  hasPreview: boolean,
  hasStudy: boolean
): WorkbenchTab => {
  if (lineageParam === "study") return hasStudy ? "study" : "lineage";
  if (lineageParam === "preview") return hasPreview ? "preview" : "files";
  if (lineageParam === "files") return "files";
  return "lineage";
};

const toLineageParam = (tab: WorkbenchTab): string => {
  if (tab === "study") return "study";
  if (tab === "files") return "files";
  if (tab === "preview") return "preview";
  return "1";
};

const formatErrorMessage = (error: unknown): string | null => {
  if (!error) return null;
  return error instanceof Error ? error.message : String(error);
};

const buildFallbackAssistant = (
  assistantId: string,
  name: string
): Assistant => ({
  assistant_id: assistantId,
  graph_id: assistantId,
  created_at: new Date().toISOString(),
  updated_at: new Date().toISOString(),
  config: {},
  metadata: {},
  version: 1,
  name,
  context: {},
});

const useAssistantLoader = (config: StandaloneConfig): Assistant | null => {
  const client = useClient();
  const [assistant, setAssistant] = useState<Assistant | null>(null);

  useEffect(() => {
    if (!config.deploymentUrl) return;
    let active = true;
    const isUUID =
      /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i.test(
        config.assistantId
      );

    const load = async () => {
      if (isUUID) {
        try {
          const data = await client.assistants.get(config.assistantId);
          if (active) setAssistant(data);
        } catch (error) {
          console.error("Failed to fetch assistant:", error);
          if (active) setAssistant(buildFallbackAssistant(config.assistantId, "Assistant"));
        }
        return;
      }
      try {
        const assistants = await client.assistants.search({
          graphId: config.assistantId,
          limit: 100,
        });
        const def = assistants.find((item) => item.metadata?.["created_by"] === "system");
        if (!def) throw new Error("No default assistant found");
        if (active) setAssistant(def);
      } catch (error) {
        console.error(
          "Failed to find default assistant from graph_id: try setting the assistant_id directly:",
          error
        );
        if (active) {
          setAssistant(buildFallbackAssistant(config.assistantId, config.assistantId));
        }
      }
    };

    void load();
    return () => { active = false; };
  }, [client, config.assistantId, config.deploymentUrl]);

  return assistant;
};

const useDockResize = (isDesktop: boolean, desktopSidebarOpen: boolean) => {
  const [dockFrac, setDockFrac] = useState<number>(DOCK_DEFAULT_FRAC);
  const [isResizingDock, setIsResizingDock] = useState(false);
  const cleanupRef = useRef<(() => void) | null>(null);

  useEffect(() => {
    const stored = readStoredDockFrac();
    if (stored !== null) setDockFrac(stored);
    return () => { cleanupRef.current?.(); };
  }, []);

  const handleDockResizeStart = useCallback(
    (event: React.PointerEvent<HTMLDivElement>) => {
      event.preventDefault();
      cleanupRef.current?.();
      const handleEl = event.currentTarget;
      const pointerId = event.pointerId;
      const sidebarAllowance = isDesktop && desktopSidebarOpen ? SIDEBAR_WIDTH_PX : 0;
      const maxWidth = Math.max(
        DOCK_MIN_WIDTH_PX,
        window.innerWidth - CHAT_MIN_WIDTH_PX - sidebarAllowance
      );

      const handlePointerMove = (moveEvent: PointerEvent) => {
        const nextWidth = Math.round(window.innerWidth - moveEvent.clientX);
        const clampedPx = Math.max(DOCK_MIN_WIDTH_PX, Math.min(maxWidth, nextWidth));
        const nextFrac = Math.min(
          DOCK_FRAC_MAX,
          Math.max(DOCK_FRAC_MIN, clampedPx / window.innerWidth)
        );
        setDockFrac(nextFrac);
        try {
          window.sessionStorage.setItem(DOCK_FRAC_STORAGE_KEY, nextFrac.toFixed(4));
        } catch {
          // Ignore sessionStorage restrictions.
        }
      };

      const cleanup = () => {
        window.removeEventListener("pointermove", handlePointerMove);
        window.removeEventListener("pointerup", cleanup);
        window.removeEventListener("pointercancel", cleanup);
        try {
          if (handleEl.hasPointerCapture?.(pointerId)) {
            handleEl.releasePointerCapture(pointerId);
          }
        } catch {
          // Ignore synthetic pointer release errors.
        }
        document.body.style.userSelect = "";
        setIsResizingDock(false);
        cleanupRef.current = null;
      };

      try {
        handleEl.setPointerCapture?.(pointerId);
      } catch {
        // Ignore synthetic pointer capture errors.
      }
      cleanupRef.current = cleanup;
      setIsResizingDock(true);
      document.body.style.userSelect = "none";
      window.addEventListener("pointermove", handlePointerMove);
      window.addEventListener("pointerup", cleanup);
      window.addEventListener("pointercancel", cleanup);
    },
    [isDesktop, desktopSidebarOpen]
  );

  return { dockFrac, isResizingDock, handleDockResizeStart };
};

const useViewportWidth = (): number => {
  // HomePageInner mounts only on the client after config resolves, so reading
  // window.innerWidth directly avoids a narrow-viewport double mount.
  const [viewportWidth, setViewportWidth] = useState(() =>
    typeof window !== "undefined" ? window.innerWidth : 1280
  );
  useEffect(() => {
    const handleResize = () => setViewportWidth(window.innerWidth);
    handleResize();
    window.addEventListener("resize", handleResize);
    return () => window.removeEventListener("resize", handleResize);
  }, []);
  return viewportWidth;
};

const computeDockWidthStyle = (
  dockFrac: number,
  isDesktop: boolean,
  desktopSidebarOpen: boolean
): string => {
  const offset = isDesktop && desktopSidebarOpen ? "15.5rem" : "0px";
  return `clamp(22.5rem, ${(dockFrac * 100).toFixed(2)}vw, max(22.5rem, calc(100vw - ${offset} - 32.5rem)))`;
};

function HomePageInner({ config }: { config: StandaloneConfig }) {
  const [threadId, setThreadId] = useQueryState("threadId");
  const [lineage, setLineage] = useQueryState("lineage");
  const [workspaceId] = useQueryState("workspace");
  const [sidebarParam, setSidebarParam] = useQueryState("sidebar");

  const threadsQuery = useThreads({ limit: THREAD_PAGE_SIZE });
  const threads = useMemo(() => threadsQuery.data?.flat() ?? [], [threadsQuery.data]);
  const interruptCount = useMemo(
    () => threads.filter((item) => item.status === "interrupted").length,
    [threads]
  );
  const hasMoreThreads = (threadsQuery.data?.at(-1)?.length ?? 0) === THREAD_PAGE_SIZE;
  const threadsError = formatErrorMessage(threadsQuery.error);

  const viewportWidth = useViewportWidth();
  const [desktopSidebarOpen, setDesktopSidebarOpen] = useState(() => sidebarParam !== "0" && !lineage);
  const [mobileSheetOpen, setMobileSheetOpen] = useState(false);
  const [fileTreeRefreshToken, setFileTreeRefreshToken] = useState(0);
  const [settingsModalOpen, setSettingsModalOpen] = useState(false);
  const [onboardingOpen, setOnboardingOpen] = useState(false);
  const [settingsSection, setSettingsSection] = useState<
    SettingsSectionId | undefined
  >(undefined);
  const [focusRunId, setFocusRunId] = useState<string | null>(null);
  const [previewTarget, setPreviewTarget] = useState<PreviewTarget | null>(null);
  const assistant = useAssistantLoader(config);
  const threadStudy = useThreadStudy({
    deploymentUrl: config.deploymentUrl,
    workspaceId,
    threadId,
  });
  const { tStudy } = useStudyMessages();
  const workbenchOpen = Boolean(lineage);
  const workbenchTab = resolveWorkbenchTab(
    lineage,
    Boolean(previewTarget),
    Boolean(threadStudy.study)
  );
  const prevWorkbenchOpenRef = useRef(workbenchOpen);
  const prevWorkspaceIdRef = useRef(workspaceId);

  useEffect(() => {
    if (workbenchOpen && !prevWorkbenchOpenRef.current) {
      setDesktopSidebarOpen(false);
      setMobileSheetOpen(false);
    }
    prevWorkbenchOpenRef.current = workbenchOpen;
  }, [workbenchOpen]);

  useEffect(() => {
    if (prevWorkspaceIdRef.current === workspaceId) return;
    prevWorkspaceIdRef.current = workspaceId;
    setPreviewTarget(null);
    setFocusRunId(null);
    if (lineage === "preview") void setLineage("files");
  }, [workspaceId, lineage, setLineage]);

  const isDesktop = viewportWidth >= DESKTOP_BREAKPOINT;
  const sidebarOpen = isDesktop ? desktopSidebarOpen : mobileSheetOpen;
  const { dockFrac, isResizingDock, handleDockResizeStart } = useDockResize(isDesktop, desktopSidebarOpen);
  const inlineDockThreshold = isDesktop && desktopSidebarOpen
    ? SIDEBAR_WIDTH_PX + CHAT_MIN_WIDTH_PX + DOCK_MIN_WIDTH_PX
    : INLINE_DOCK_MIN_VIEWPORT;
  const isInlineDock = viewportWidth >= inlineDockThreshold;

  const collapseSidebars = useCallback(() => {
    setDesktopSidebarOpen(false);
    setMobileSheetOpen(false);
  }, []);
  const handleOpenSidebar = useCallback(() => {
    if (!isDesktop) { setMobileSheetOpen(true); return; }
    setDesktopSidebarOpen(true);
    if (sidebarParam === "0") void setSidebarParam(null);
  }, [isDesktop, sidebarParam, setSidebarParam]);
  const handleCloseSidebar = useCallback(() => {
    if (!isDesktop) { setMobileSheetOpen(false); return; }
    setDesktopSidebarOpen(false);
    void setSidebarParam("0");
  }, [isDesktop, setSidebarParam]);
  const handlePreviewFile = useCallback((path: string, hint?: string | null) => {
    collapseSidebars();
    setPreviewTarget({ path, hint });
    void setLineage("preview");
  }, [collapseSidebars, setLineage]);
  const handleLocateInLineage = useCallback((runId: string) => {
    setFocusRunId(runId);
    collapseSidebars();
    void setLineage("1");
  }, [collapseSidebars, setLineage]);
  const handleClearPreview = useCallback(() => {
    setPreviewTarget(null);
    if (lineage === "preview") void setLineage("files");
  }, [lineage, setLineage]);
  const handleFilesMaybeChanged = useCallback(() => setFileTreeRefreshToken((prev) => prev + 1), []);
  const handleOpenSettings = useCallback((section?: SettingsSectionId) => {
    setSettingsSection(section);
    setSettingsModalOpen(true);
  }, []);
  const handleSettingsOpenChange = useCallback((open: boolean) => {
    setSettingsModalOpen(open);
    if (!open) setSettingsSection(undefined);
  }, []);
  const handleOpenExperienceSettings = useCallback(() => handleOpenSettings("experience"), [handleOpenSettings]);
  const {
    studies,
    study,
    selectStudy,
    isRunning: isThreadStudyRunning,
    isCancelling,
    cancelActiveStudy,
    onMessagesChange,
    runHighlight,
  } = threadStudy;
  const handleOpenStudy = useCallback(() => {
    collapseSidebars();
    void setLineage(toLineageParam("study"));
  }, [collapseSidebars, setLineage]);
  const studyStatus = useMemo(() => {
    if (!study) return null;
    const running = isThreadStudyRunning && isStudyPhaseRunning(study.phase);
    let label =
      studies.length > 1
        ? tStudy("panel.openChipCount", { count: studies.length })
        : tStudy("panel.openChip");
    if (running) {
      label =
        study.budget_trials > 0
          ? tStudy("panel.openChipRunning", {
              current: Math.min(study.trials.length, study.budget_trials),
              total: study.budget_trials,
            })
          : tStudy("panel.openChipRunningOpen", {
              current: study.trials.length,
            });
    }
    return { running, label, onOpen: handleOpenStudy };
  }, [studies.length, study, isThreadStudyRunning, tStudy, handleOpenStudy]);
  const dockWidthStyle = computeDockWidthStyle(dockFrac, isDesktop, desktopSidebarOpen);

  return (
    <>
      <div className="flex h-screen w-full overflow-hidden bg-background">
        <SidebarHost
          isDesktop={isDesktop}
          desktopSidebarOpen={desktopSidebarOpen}
          mobileSheetOpen={mobileSheetOpen}
          onMobileOpenChange={setMobileSheetOpen}
        >
          <ProjectSidebar
            deploymentUrl={config.deploymentUrl}
            threads={threads}
            isLoadingThreads={threadsQuery.isLoading}
            threadsError={threadsError}
            hasMoreThreads={hasMoreThreads}
            isLoadingMoreThreads={threadsQuery.isValidating}
            onLoadMoreThreads={() => void threadsQuery.setSize(threadsQuery.size + 1)}
            onOpenSettings={() => { if (!isDesktop) setMobileSheetOpen(false); handleOpenSettings(); }}
            onNavigate={() => { if (!isDesktop) setMobileSheetOpen(false); }}
            onClose={handleCloseSidebar}
          />
        </SidebarHost>

        <main className="flex min-w-0 flex-1 flex-col overflow-hidden bg-background">
          <TopAppHeader
            sidebarOpen={sidebarOpen}
            workbenchOpen={workbenchOpen}
            interruptCount={interruptCount}
            hasThreadId={Boolean(threadId)}
            studyStatus={studyStatus}
            onOpenSidebar={handleOpenSidebar}
            onNewThread={() => void setThreadId(null)}
            onOpenSettings={() => handleOpenSettings()}
            onOpenWorkbench={() => { collapseSidebars(); void setLineage(toLineageParam("lineage")); }}
          />
          <div className="flex min-h-0 min-w-0 flex-1 flex-col overflow-hidden">
            <ChatProvider activeAssistant={assistant} onHistoryRevalidate={() => void threadsQuery.mutate()}>
              <ChatInterface
                assistant={assistant}
                onMessagesChange={onMessagesChange}
                onPreviewFile={handlePreviewFile}
                onLocateInLineage={handleLocateInLineage}
                onFilesMaybeChanged={handleFilesMaybeChanged}
              />
            </ChatProvider>
          </div>
        </main>

        <WorkbenchDockHost
          open={workbenchOpen}
          isInlineDock={isInlineDock}
          dockWidthStyle={dockWidthStyle}
          isResizingDock={isResizingDock}
          onResizeStart={handleDockResizeStart}
          onClose={() => void setLineage(null)}
        >
          <WorkbenchPanel
            activeTab={workbenchTab}
            onTabChange={(tab) => void setLineage(toLineageParam(tab))}
            isOpen={workbenchOpen}
            deploymentUrl={config.deploymentUrl}
            workspaceId={workspaceId}
            threadId={threadId}
            focusRunId={focusRunId}
            runHighlight={runHighlight}
            studies={studies}
            study={study}
            isStudyCancelling={isCancelling}
            onSelectStudy={selectStudy}
            onCancelStudy={() => void cancelActiveStudy()}
            onLocateRun={handleLocateInLineage}
            onOpenExperienceSettings={handleOpenExperienceSettings}
            onClearFocusRun={() => setFocusRunId(null)}
            previewTarget={previewTarget}
            fileTreeRefreshToken={fileTreeRefreshToken}
            onPreviewFile={handlePreviewFile}
            onSelectPreviewTarget={(path, hint) => setPreviewTarget({ path, hint })}
            onClearPreview={handleClearPreview}
            onClose={() => void setLineage(null)}
          />
        </WorkbenchDockHost>
      </div>
      <SettingsModal
        open={settingsModalOpen}
        onOpenChange={handleSettingsOpenChange}
        deploymentUrl={config.deploymentUrl}
        initialSection={settingsSection}
        onOpenOnboarding={() => setOnboardingOpen(true)}
      />
      <OnboardingWizard
        deploymentUrl={config.deploymentUrl}
        open={onboardingOpen}
        onOpenChange={setOnboardingOpen}
      />
    </>
  );
}

function PageLoadingFallback() {
  const { t } = useLocale();
  return (
    <div className="flex h-screen items-center justify-center bg-background">
      <p className="text-muted-foreground">{t("common.loading")}</p>
    </div>
  );
}

function HomePageContent() {
  const [queryAssistantId] = useQueryState("assistantId");
  // Keep initial render identical between SSR and client hydration because
  // frozen getConfig() / useThreads() branch on typeof window !== "undefined".
  const [config, setConfig] = useState<StandaloneConfig | null>(null);

  useEffect(() => {
    const syncConfig = () => setConfig(getConfig() ?? FALLBACK_CONFIG);
    syncConfig();
    window.addEventListener(CONFIG_UPDATED_EVENT, syncConfig);
    return () => window.removeEventListener(CONFIG_UPDATED_EVENT, syncConfig);
  }, []);

  const effectiveConfig = useMemo<StandaloneConfig | null>(() => {
    if (!config) return null;
    return {
      ...config,
      assistantId: queryAssistantId || config.assistantId || "deepagent",
    };
  }, [config, queryAssistantId]);

  if (!effectiveConfig) return <PageLoadingFallback />;

  const langsmithApiKey =
    effectiveConfig.langsmithApiKey ||
    process.env.NEXT_PUBLIC_LANGSMITH_API_KEY ||
    "";

  return (
    <ClientProvider deploymentUrl={effectiveConfig.deploymentUrl} apiKey={langsmithApiKey}>
      <HomePageInner config={effectiveConfig} />
    </ClientProvider>
  );
}

export default function HomePage() {
  return (
    <Suspense fallback={<PageLoadingFallback />}>
      <HomePageContent />
    </Suspense>
  );
}
