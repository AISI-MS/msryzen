"use client";

import React, { useEffect, useMemo, useRef, useState } from "react";
import { useQueryState } from "nuqs";
import {
  ChevronDown, ChevronRight, CircleAlert, CircleX, Folder, FolderMinus,
  FolderPlus, Loader2, LoaderCircle, MessageSquare, MoreHorizontal,
  PanelLeftClose, Plus, Search, Settings, SquarePen, X,
} from "lucide-react";
import { Button } from "@/components/ui/button";
import { cn } from "@/lib/utils";
import { FolderBrowser } from "@/msryzen/components/FolderBrowser";
import { MsryzenMark } from "@/msryzen/components/MsryzenMark";
import { useWorkspaces } from "@/msryzen/hooks/use-workspaces";
import { type MessageKey, type Translator, useLocale } from "@/msryzen/i18n";
import { groupByProject } from "@/msryzen/lib/projects";
import type { ProjectGroup, ThreadSummary, Workspace } from "@/msryzen/types";

const COLLAPSED_STORAGE_KEY = "msryzen:sidebar-collapsed-projects";
const ORPHAN_GROUP_ID = "__orphan__";

type ProjectSidebarProps = {
  deploymentUrl?: string;
  threads: ThreadSummary[];
  isLoadingThreads: boolean;
  threadsError?: string | null;
  hasMoreThreads?: boolean;
  isLoadingMoreThreads?: boolean;
  onLoadMoreThreads?: () => void;
  onOpenSettings?: () => void;
  onNavigate?: () => void;
  onClose: () => void;
};

const THREAD_STATUS_KEYS: Record<ThreadSummary["status"], MessageKey> = {
  idle: "threads.status.idle",
  busy: "threads.status.busy",
  interrupted: "threads.status.interrupted",
  error: "threads.status.error",
};

const ACTION_ROW_CLASS =
  "flex h-[38px] w-full items-center gap-2.5 rounded-[10px] px-2.5 text-sm text-sidebar-foreground transition-colors outline-none hover:bg-hover focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-inset";

const formatThreadTitle = (title: string, t: Translator): string =>
  title === "Untitled Thread" ? t("threads.untitled") : title;

const loadCollapsedIds = (): Set<string> => {
  if (typeof window === "undefined") return new Set();
  try {
    const raw = window.localStorage.getItem(COLLAPSED_STORAGE_KEY);
    const parsed: unknown = raw ? JSON.parse(raw) : null;
    if (!Array.isArray(parsed)) return new Set();
    return new Set(parsed.filter((v): v is string => typeof v === "string"));
  } catch {
    return new Set();
  }
};

const saveCollapsedIds = (ids: Set<string>): void => {
  if (typeof window === "undefined") return;
  try {
    window.localStorage.setItem(COLLAPSED_STORAGE_KEY, JSON.stringify(Array.from(ids)));
  } catch {
    // Ignore storage quota or private-mode errors; in-memory state still works.
  }
};

const matchesQuery = (
  thread: ThreadSummary,
  query: string,
  t: Translator,
  workspaceText = ""
): boolean => {
  const title = formatThreadTitle(thread.title, t).toLowerCase();
  return (
    title.includes(query) ||
    thread.title.toLowerCase().includes(query) ||
    workspaceText.toLowerCase().includes(query)
  );
};

const getOrphanThreads = (
  workspaces: Workspace[] | undefined,
  threads: ThreadSummary[]
): ThreadSummary[] => {
  const knownIds = new Set((workspaces ?? []).map((w) => w.id));
  return threads
    .filter((item) => !item.workspaceId || !knownIds.has(item.workspaceId))
    .sort((a, b) => b.updatedAt.getTime() - a.updatedAt.getTime());
};

const filterGroups = (
  groups: ProjectGroup[],
  query: string,
  t: Translator
): ProjectGroup[] => {
  if (!query) return groups;
  return groups
    .map((group) => {
      const wsText = `${group.workspace.name} ${group.workspace.path}`;
      return {
        ...group,
        threads: group.threads.filter((item) => matchesQuery(item, query, t, wsText)),
      };
    })
    .filter((group) => group.threads.length > 0);
};

const findOwnerGroupId = (
  threadId: string | null,
  groups: ProjectGroup[],
  orphans: ThreadSummary[]
): string | null => {
  if (!threadId) return null;
  const owner = groups.find((g) => g.threads.some((item) => item.id === threadId));
  if (owner) return owner.workspace.id;
  return orphans.some((item) => item.id === threadId) ? ORPHAN_GROUP_ID : null;
};

function ThreadStatusIcon(props: { status: ThreadSummary["status"] }) {
  const { status } = props;
  const { t } = useLocale();
  const label = t(THREAD_STATUS_KEYS[status]);
  if (status === "busy") {
    return (
      <LoaderCircle
        className="h-3.5 w-3.5 shrink-0 animate-spin text-muted-foreground"
        aria-label={label}
      />
    );
  }
  if (status === "interrupted") {
    return <CircleAlert className="h-3.5 w-3.5 shrink-0 text-warning" aria-label={label} />;
  }
  if (status === "error") {
    return <CircleX className="h-3.5 w-3.5 shrink-0 text-danger" aria-label={label} />;
  }
  return null;
}

type SidebarSearchActionProps = { query: string; onQueryChange: (next: string) => void };
type SidebarHeaderProps = {
  searchQuery: string;
  onSearchQueryChange: (next: string) => void;
  onNewThread: () => void;
  onClose: () => void;
};
type ThreadRowProps = { thread: ThreadSummary; selected: boolean; onOpen: (id: string) => void };
type ProjectMenuProps = { canRemove: boolean; onRemove: () => void; onClose: () => void };
type ProjectSectionProps = {
  group: ProjectGroup;
  collapsed: boolean;
  threadId: string | null;
  onToggle: () => void;
  onNewThread: () => void;
  onRemove: () => void;
  onOpen: (id: string) => void;
};

function SidebarSearchAction(props: SidebarSearchActionProps) {
  const { query, onQueryChange } = props;
  const { t } = useLocale();
  const [open, setOpen] = useState(false);
  const inputRef = useRef<HTMLInputElement>(null);

  useEffect(() => {
    if (open) inputRef.current?.focus();
  }, [open]);

  const handleClose = () => {
    onQueryChange("");
    setOpen(false);
  };

  if (!open) {
    return (
      <button
        type="button"
        data-testid="sidebar-search"
        onClick={() => setOpen(true)}
        className={ACTION_ROW_CLASS}
      >
        <Search className="h-4 w-4 shrink-0 text-muted-foreground" aria-hidden="true" />
        <span className="truncate">{t("sidebar.search")}</span>
      </button>
    );
  }

  return (
    <div className="flex h-[38px] w-full items-center gap-2 rounded-[10px] border border-line-strong bg-card px-2.5 focus-within:border-foreground/40">
      <Search className="h-4 w-4 shrink-0 text-muted-foreground" aria-hidden="true" />
      <input
        ref={inputRef}
        data-testid="sidebar-search-input"
        type="search"
        value={query}
        onChange={(e) => onQueryChange(e.target.value)}
        onKeyDown={(e) => {
          if (e.key === "Escape") {
            e.preventDefault();
            e.stopPropagation();
            handleClose();
          }
        }}
        aria-label={t("sidebar.search")}
        placeholder={t("sidebar.searchPlaceholder")}
        autoComplete="off"
        className="min-w-0 flex-1 bg-transparent text-sm text-foreground outline-none placeholder:text-fg-subtle [&::-webkit-search-cancel-button]:hidden"
      />
      <button
        type="button"
        onClick={handleClose}
        aria-label={t("sidebar.searchClear")}
        title={t("sidebar.searchClear")}
        className="flex h-6 w-6 shrink-0 items-center justify-center rounded-md text-muted-foreground hover:bg-hover hover:text-foreground"
      >
        <X className="h-3.5 w-3.5" />
      </button>
    </div>
  );
}

function SidebarHeader(props: SidebarHeaderProps) {
  const { searchQuery, onSearchQueryChange, onNewThread, onClose } = props;
  const { t } = useLocale();
  return (
    <>
      <div className="flex h-12 shrink-0 items-center justify-between px-3">
        <div className="flex items-center gap-2">
          <MsryzenMark className="h-[22px] w-[22px] shrink-0" />
          <span className="text-sm font-semibold tracking-tight text-sidebar-foreground">
            {t("header.brand")}
          </span>
        </div>
        <Button
          variant="ghost" size="icon"
          className="h-8 w-8 text-muted-foreground hover:bg-hover hover:text-foreground"
          onClick={onClose} aria-label={t("sidebar.hide")} title={t("sidebar.hide")}
        >
          <PanelLeftClose className="h-4 w-4" />
        </Button>
      </div>
      <div className="flex flex-col gap-0.5 px-2 pb-1">
        <button type="button" onClick={onNewThread} className={ACTION_ROW_CLASS}>
          <SquarePen className="h-4 w-4 shrink-0 text-muted-foreground" aria-hidden="true" />
          <span className="truncate">{t("sidebar.newThread")}</span>
        </button>
        <SidebarSearchAction query={searchQuery} onQueryChange={onSearchQueryChange} />
      </div>
    </>
  );
}

function ThreadRow(props: ThreadRowProps) {
  const { thread, selected, onOpen } = props;
  const { t } = useLocale();
  const title = formatThreadTitle(thread.title, t);
  const statusLabel = t(THREAD_STATUS_KEYS[thread.status]);
  return (
    <button
      type="button"
      onClick={() => onOpen(thread.id)}
      aria-current={selected ? "page" : undefined}
      title={thread.status === "idle" ? title : `${title} (${statusLabel})`}
      className={cn(
        "flex h-9 w-full items-center gap-2 rounded-[10px] pl-8 pr-2.5 text-left text-sm transition-colors outline-none focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-inset",
        selected
          ? "bg-selected font-medium text-foreground"
          : "text-sidebar-foreground hover:bg-hover"
      )}
    >
      <span className="min-w-0 flex-1 truncate">{title}</span>
      <ThreadStatusIcon status={thread.status} />
    </button>
  );
}

function ProjectMenu(props: ProjectMenuProps) {
  const { canRemove, onRemove, onClose } = props;
  const { t } = useLocale();
  const ref = useRef<HTMLDivElement>(null);

  useEffect(() => {
    const outside = (e: MouseEvent) => {
      if (ref.current && !ref.current.contains(e.target as Node)) onClose();
    };
    document.addEventListener("mousedown", outside);
    return () => document.removeEventListener("mousedown", outside);
  }, [onClose]);

  return (
    <div ref={ref} role="menu" className="absolute right-1 top-8 z-20 w-56 rounded-lg border border-line bg-popover p-1 shadow-float">
      <button
        type="button" role="menuitem" disabled={!canRemove} onClick={onRemove}
        className="flex w-full items-start gap-2 rounded-md px-2 py-1.5 text-left text-sm hover:bg-hover disabled:cursor-not-allowed disabled:opacity-60 disabled:hover:bg-transparent"
      >
        <FolderMinus className="mt-0.5 h-4 w-4 shrink-0" />
        <span>
          {t("sidebar.remove")}
          <span className="block text-xs text-muted-foreground">
            {canRemove ? t("sidebar.removeKeepDisk") : t("sidebar.removeRequiresEmpty")}
          </span>
        </span>
      </button>
    </div>
  );
}

function ProjectSection(props: ProjectSectionProps) {
  const { group, collapsed, threadId, onToggle, onNewThread, onRemove, onOpen } = props;
  const { t } = useLocale();
  const { workspace, hint, threads } = group;
  const [menu, setMenu] = useState(false);

  return (
    <div className="mb-1">
      <div className="group/project relative flex h-9 items-center rounded-[10px] hover:bg-hover">
        <button
          type="button" onClick={onToggle} aria-expanded={!collapsed} title={workspace.path}
          className="flex min-w-0 flex-1 items-center gap-2 px-2 py-1.5 text-left text-sm text-sidebar-foreground"
        >
          {collapsed ? <ChevronRight className="h-3.5 w-3.5 shrink-0 text-muted-foreground" /> : <ChevronDown className="h-3.5 w-3.5 shrink-0 text-muted-foreground" />}
          <Folder className="h-4 w-4 shrink-0 text-muted-foreground" />
          <span className="truncate font-medium">{workspace.name}</span>
          {hint && <span className="truncate text-xs text-muted-foreground">{hint}</span>}
        </button>
        <div className={cn("flex items-center pr-1 opacity-0 transition-opacity group-hover/project:opacity-100", menu && "opacity-100")}>
          <Button
            variant="ghost" size="icon" className="h-6 w-6 hover:bg-selected"
            onClick={() => setMenu((v) => !v)}
            aria-label={t("sidebar.moreActionsFor", { name: workspace.name })} title={t("sidebar.moreActions")}
          >
            <MoreHorizontal className="h-4 w-4" />
          </Button>
          <Button
            variant="ghost" size="icon" className="h-6 w-6 hover:bg-selected"
            onClick={onNewThread}
            aria-label={t("sidebar.newThreadInFor", { name: workspace.name })} title={t("sidebar.newThreadIn")}
          >
            <Plus className="h-4 w-4" />
          </Button>
        </div>
        {menu && (
          <ProjectMenu
            canRemove={threads.length === 0}
            onRemove={() => { setMenu(false); onRemove(); }}
            onClose={() => setMenu(false)}
          />
        )}
      </div>
      {!collapsed && threads.length === 0 && (
        <p className="py-1 pl-8 text-xs text-muted-foreground">{t("sidebar.noThreads")}</p>
      )}
      {!collapsed && threads.map((item) => (
        <ThreadRow key={item.id} thread={item} selected={item.id === threadId} onOpen={onOpen} />
      ))}
    </div>
  );
}

type SidebarThreadListProps = {
  groups: ProjectGroup[];
  orphans: ThreadSummary[];
  collapsed: Set<string>;
  searchActive: boolean;
  showEmptyProjects: boolean;
  threadId: string | null;
  threadsError?: string | null;
  showLoading: boolean;
  hasMoreThreads?: boolean;
  isLoadingMoreThreads?: boolean;
  onLoadMoreThreads?: () => void;
  onToggleGroup: (id: string) => void;
  onNewThreadIn: (id: string) => void;
  onRemoveProject: (id: string) => void;
  onOpenThread: (id: string) => void;
  onBrowse: () => void;
};

function SidebarThreadList(props: SidebarThreadListProps) {
  const { t } = useLocale();
  const hasSearchNoMatch =
    props.searchActive && props.groups.length === 0 && props.orphans.length === 0;
  const orphanCollapsed = !props.searchActive && props.collapsed.has(ORPHAN_GROUP_ID);

  return (
    <div className="min-h-0 flex-1 overflow-y-auto overflow-x-hidden">
      <div className="px-2 pb-4">
        {props.threadsError && <p className="px-2 text-sm text-destructive">{props.threadsError}</p>}
        {props.showLoading && (
          <div className="flex justify-center py-4">
            <Loader2 className="h-4 w-4 animate-spin text-muted-foreground" />
          </div>
        )}
        {props.showEmptyProjects && (
          <button
            type="button"
            onClick={props.onBrowse}
            className="w-full rounded-[10px] px-3 py-2 text-left text-sm text-muted-foreground hover:bg-hover"
          >
            {t("sidebar.emptyProjects")}
          </button>
        )}
        {hasSearchNoMatch && (
          <p className="px-3 py-4 text-center text-xs text-muted-foreground">
            {t("sidebar.searchEmpty")}
          </p>
        )}
        {props.groups.map((group) => (
          <ProjectSection
            key={group.workspace.id}
            group={group}
            collapsed={!props.searchActive && props.collapsed.has(group.workspace.id)}
            threadId={props.threadId}
            onToggle={() => props.onToggleGroup(group.workspace.id)}
            onNewThread={() => props.onNewThreadIn(group.workspace.id)}
            onRemove={() => props.onRemoveProject(group.workspace.id)}
            onOpen={props.onOpenThread}
          />
        ))}
        {props.orphans.length > 0 && (
          <div className="mb-1">
            <button
              type="button"
              onClick={() => props.onToggleGroup(ORPHAN_GROUP_ID)}
              aria-expanded={!orphanCollapsed}
              className="flex h-9 w-full items-center gap-2 rounded-[10px] px-2 text-left text-sm text-sidebar-foreground transition-colors hover:bg-hover"
            >
              {orphanCollapsed ? (
                <ChevronRight className="h-3.5 w-3.5 shrink-0 text-muted-foreground" />
              ) : (
                <ChevronDown className="h-3.5 w-3.5 shrink-0 text-muted-foreground" />
              )}
              <MessageSquare className="h-4 w-4 shrink-0 text-muted-foreground" />
              <span className="truncate font-medium">{t("sidebar.otherConversations")}</span>
            </button>
            {!orphanCollapsed &&
              props.orphans.map((item) => (
                <ThreadRow key={item.id} thread={item} selected={item.id === props.threadId} onOpen={props.onOpenThread} />
              ))}
          </div>
        )}
        {props.hasMoreThreads && props.onLoadMoreThreads && (
          <Button
            variant="ghost" size="sm"
            className="mt-2 w-full rounded-[10px] text-muted-foreground hover:bg-hover"
            onClick={props.onLoadMoreThreads}
          >
            {props.isLoadingMoreThreads ? <Loader2 className="h-4 w-4 animate-spin" /> : t("sidebar.showMore")}
          </Button>
        )}
      </div>
    </div>
  );
}

export function ProjectSidebar(props: ProjectSidebarProps) {
  const { t } = useLocale();
  const [threadId, setThreadId] = useQueryState("threadId");
  const {
    deploymentUrl, workspaces, workspaceId, setWorkspaceId,
    startNewThread, addProject, removeProject,
  } = useWorkspaces(props.deploymentUrl);
  const [collapsed, setCollapsed] = useState<Set<string>>(() => new Set());
  const [searchQuery, setSearchQuery] = useState("");
  const [browsing, setBrowsing] = useState(false);

  // Hydrate persisted collapse state after mount to keep SSR and client HTML identical.
  useEffect(() => {
    setCollapsed(loadCollapsedIds());
  }, []);

  const groups = useMemo(
    () => groupByProject(workspaces ?? [], props.threads),
    [workspaces, props.threads]
  );
  const orphanThreads = useMemo(
    () => getOrphanThreads(workspaces, props.threads),
    [workspaces, props.threads]
  );

  // Sync active workspace to the open thread, or pick the latest project for new threads.
  useEffect(() => {
    const open = props.threads.find((item) => item.id === threadId);
    if (open?.workspaceId && open.workspaceId !== workspaceId) {
      setWorkspaceId(open.workspaceId);
    } else if (!threadId && !workspaceId && groups.length > 0) {
      setWorkspaceId(groups[0].workspace.id);
    }
  }, [props.threads, threadId, workspaceId, groups, setWorkspaceId]);

  // Auto-expand the group containing the currently selected thread so it stays visible.
  useEffect(() => {
    const targetId = findOwnerGroupId(threadId, groups, orphanThreads);
    if (!targetId) return;
    setCollapsed((prev) => {
      if (!prev.has(targetId)) return prev;
      const next = new Set(prev);
      next.delete(targetId);
      saveCollapsedIds(next);
      return next;
    });
  }, [threadId, groups, orphanThreads]);

  const normalizedQuery = searchQuery.trim().toLowerCase();
  const visibleGroups = useMemo(
    () => filterGroups(groups, normalizedQuery, t),
    [groups, normalizedQuery, t]
  );
  const visibleOrphans = useMemo(
    () =>
      normalizedQuery
        ? orphanThreads.filter((item) => matchesQuery(item, normalizedQuery, t))
        : orphanThreads,
    [orphanThreads, normalizedQuery, t]
  );

  const toggleGroup = (id: string) => {
    setCollapsed((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      saveCollapsedIds(next);
      return next;
    });
  };

  return (
    <div className="flex h-full w-full flex-col bg-sidebar">
      <SidebarHeader
        searchQuery={searchQuery}
        onSearchQueryChange={setSearchQuery}
        onNewThread={() => {
          startNewThread(workspaceId);
          props.onNavigate?.();
        }}
        onClose={props.onClose}
      />
      <div className="flex items-center justify-between px-4 pb-1 pt-2">
        <span className="text-xs font-medium text-fg-subtle">{t("sidebar.projects")}</span>
        <Button
          variant="ghost" size="icon"
          className="h-6 w-6 text-muted-foreground hover:bg-hover hover:text-foreground"
          onClick={() => setBrowsing(true)} aria-label={t("sidebar.addProject")} title={t("sidebar.addProject")}
        >
          <FolderPlus className="h-4 w-4" />
        </Button>
      </div>
      <SidebarThreadList
        groups={visibleGroups} orphans={visibleOrphans} collapsed={collapsed}
        searchActive={Boolean(normalizedQuery)}
        showEmptyProjects={!normalizedQuery && workspaces?.length === 0 && orphanThreads.length === 0}
        threadId={threadId} threadsError={props.threadsError}
        showLoading={props.isLoadingThreads && props.threads.length === 0}
        hasMoreThreads={props.hasMoreThreads} isLoadingMoreThreads={props.isLoadingMoreThreads}
        onLoadMoreThreads={props.onLoadMoreThreads} onToggleGroup={toggleGroup}
        onNewThreadIn={(id) => {
          startNewThread(id);
          props.onNavigate?.();
        }}
        onRemoveProject={removeProject}
        onOpenThread={(id) => {
          void setThreadId(id);
          props.onNavigate?.();
        }}
        onBrowse={() => setBrowsing(true)}
      />
      {props.onOpenSettings && (
        <div className="shrink-0 p-2">
          <button
            type="button" onClick={props.onOpenSettings}
            className="flex h-9 w-full items-center gap-2.5 rounded-[10px] px-2.5 text-sm text-sidebar-foreground transition-colors outline-none hover:bg-hover focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-inset"
          >
            <Settings className="h-4 w-4 shrink-0 text-muted-foreground" aria-hidden="true" />
            <span className="truncate">{t("settings.title")}</span>
          </button>
        </div>
      )}
      {browsing && (
        <FolderBrowser
          deploymentUrl={deploymentUrl}
          onSelect={(path) => { setBrowsing(false); void addProject(path); }}
          onCancel={() => setBrowsing(false)}
        />
      )}
    </div>
  );
}
