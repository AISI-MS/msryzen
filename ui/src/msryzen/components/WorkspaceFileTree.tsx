"use client";

import React, { useCallback, useEffect, useRef, useState } from "react";
import {
  ChevronDown,
  ChevronRight,
  Download,
  ExternalLink,
  File,
  Folder,
  FolderOpen,
  Globe,
  Loader2,
  RefreshCw,
} from "lucide-react";
import { Button } from "@/components/ui/button";
import { cn } from "@/lib/utils";
import {
  buildFileDownloadUrl,
  fetchWorkspaceTree,
} from "@/msryzen/api/client";
import { useDesktopReveal } from "@/msryzen/hooks/use-desktop-reveal";
import { useLocale } from "@/msryzen/i18n";
import { useWorkbenchMessages } from "@/msryzen/i18n/workbench-messages";
import { formatBytes, isHtmlReportDirName } from "@/msryzen/lib/file-preview";
import type { WorkspaceTreeNode } from "@/msryzen/types";

type WorkspaceFileTreeProps = {
  deploymentUrl: string;
  workspaceId: string | null;
  selectedPath?: string | null;
  refreshToken?: number;
  onPreviewFile: (path: string, previewHint?: string | null) => void;
};

type TreeNodeRowProps = {
  node: WorkspaceTreeNode;
  depth: number;
  deploymentUrl: string;
  workspaceId: string;
  selectedKey: string | null;
  expanded: Set<string>;
  loadingPaths: Set<string>;
  childrenByPath: Record<string, WorkspaceTreeNode[]>;
  onToggleDir: (node: WorkspaceTreeNode) => void;
  onPreviewFile: (path: string, previewHint?: string | null) => void;
  onRevealPath?: (relPath: string) => void;
};

const normalizeRelPath = (path: string): string =>
  path.replace(/^\/+/, "").replace(/\/+$/, "");

const getAncestorDirPaths = (path: string): string[] => {
  const normalized = normalizeRelPath(path);
  const parts = normalized.split("/").filter(Boolean);
  const ancestors: string[] = [];
  for (let i = 0; i < parts.length - 1; i += 1) {
    ancestors.push(parts.slice(0, i + 1).join("/"));
  }
  return ancestors;
};

const sortNodes = (nodes: WorkspaceTreeNode[]): WorkspaceTreeNode[] =>
  [...nodes].sort((a, b) => {
    if (a.is_dir !== b.is_dir) return a.is_dir ? -1 : 1;
    return a.name.localeCompare(b.name);
  });

const renderDirChevron = (isLoading: boolean, isExpanded: boolean) => {
  if (isLoading) return <Loader2 className="h-3.5 w-3.5 shrink-0 animate-spin text-muted-foreground" />;
  if (isExpanded) return <ChevronDown className="h-3.5 w-3.5 shrink-0 text-muted-foreground" />;
  return <ChevronRight className="h-3.5 w-3.5 shrink-0 text-muted-foreground" />;
};

function RevealButton(props: { label: string; onClick: () => void; hoverOnly?: boolean }) {
  const { label, onClick, hoverOnly } = props;
  return (
    <Button
      type="button"
      variant="ghost"
      size="icon"
      className={hoverOnly ? "h-6 w-6 shrink-0 opacity-0 group-hover:opacity-100" : "h-7 w-7"}
      title={label}
      aria-label={label}
      onClick={onClick}
    >
      <ExternalLink className="h-3.5 w-3.5 text-muted-foreground" />
    </Button>
  );
}

function FileRow(props: {
  node: WorkspaceTreeNode;
  indentStyle: React.CSSProperties;
  selected: boolean;
  downloadUrl: string;
  onPreviewFile: (path: string, previewHint?: string | null) => void;
  onRevealPath?: (relPath: string) => void;
}) {
  const { node, indentStyle, selected, downloadUrl, onPreviewFile, onRevealPath } = props;
  const { t } = useLocale();
  const sizeText = formatBytes(node.size);
  return (
    <div
      className={cn(
        "group flex items-center gap-1 rounded px-1 py-1 text-xs transition-colors",
        selected ? "bg-selected font-medium text-foreground" : "hover:bg-hover"
      )}
      style={indentStyle}
    >
      <button
        type="button"
        onClick={() => onPreviewFile(node.path, node.preview)}
        className="flex min-w-0 flex-1 items-center gap-1.5 pl-4 text-left"
      >
        <File className="h-3.5 w-3.5 shrink-0 text-muted-foreground" />
        <span className="truncate" title={node.path}>{node.name}</span>
      </button>
      {sizeText && (
        <span className="shrink-0 font-mono text-[11px] tabular-nums text-muted-foreground">
          {sizeText}
        </span>
      )}
      {onRevealPath && (
        <RevealButton label={t("files.revealInFolder")} onClick={() => onRevealPath(node.path)} hoverOnly />
      )}
      <a
        href={downloadUrl}
        download={node.name}
        onClick={(e) => e.stopPropagation()}
        title={t("files.download")}
        aria-label={t("files.download")}
        className="inline-flex h-6 w-6 shrink-0 items-center justify-center rounded text-muted-foreground opacity-0 hover:bg-muted hover:text-foreground group-hover:opacity-100"
      >
        <Download className="h-3.5 w-3.5" />
      </a>
    </div>
  );
}

function TreeNodeRow(props: TreeNodeRowProps) {
  const {
    node,
    depth,
    deploymentUrl,
    workspaceId,
    selectedKey,
    expanded,
    loadingPaths,
    childrenByPath,
    onToggleDir,
    onPreviewFile,
    onRevealPath,
  } = props;
  const { t } = useLocale();
  const nodeKey = normalizeRelPath(node.path);
  const isExpanded = expanded.has(nodeKey);
  const isLoading = loadingPaths.has(nodeKey);
  const isSelected = Boolean(selectedKey && selectedKey === nodeKey);
  const childNodes = childrenByPath[nodeKey] ?? node.children ?? [];
  const isHtmlDir = node.is_dir && isHtmlReportDirName(node.name);
  const indentStyle = { paddingLeft: `${depth * 14 + 8}px` };

  if (!node.is_dir) {
    return (
      <FileRow
        node={node}
        indentStyle={indentStyle}
        selected={isSelected}
        downloadUrl={buildFileDownloadUrl(deploymentUrl, workspaceId, node.path)}
        onPreviewFile={onPreviewFile}
        onRevealPath={onRevealPath}
      />
    );
  }

  return (
    <div>
      <div
        className={cn(
          "group flex items-center gap-1 rounded px-1 py-1 text-xs transition-colors",
          isSelected
            ? "bg-selected font-medium text-foreground"
            : "hover:bg-hover"
        )}
        style={indentStyle}
      >
        <button
          type="button"
          onClick={() => onToggleDir(node)}
          className="flex min-w-0 flex-1 items-center gap-1.5 text-left"
        >
          {renderDirChevron(isLoading, isExpanded)}
          {isExpanded ? (
            <FolderOpen className="h-3.5 w-3.5 shrink-0 text-warning" />
          ) : (
            <Folder className="h-3.5 w-3.5 shrink-0 text-warning" />
          )}
          <span className="truncate font-medium" title={node.path}>
            {node.name}
          </span>
        </button>
        {onRevealPath && (
          <RevealButton
            label={t("files.revealInFolder")}
            onClick={() => onRevealPath(node.path)}
            hoverOnly
          />
        )}
        {isHtmlDir && (
          <Button
            type="button"
            variant="ghost"
            size="icon"
            className="h-6 w-6 shrink-0"
            title={t("files.previewHtml")}
            aria-label={t("files.previewHtml")}
            onClick={() => onPreviewFile(node.path, "html")}
          >
            <Globe className="h-3.5 w-3.5 text-foreground" />
          </Button>
        )}
      </div>
      {isExpanded && !isLoading && childNodes.length === 0 && (
        <div
          className="py-1 text-[11px] text-muted-foreground"
          style={{ paddingLeft: `${(depth + 1) * 14 + 24}px` }}
        >
          {t("files.empty")}
        </div>
      )}
      {isExpanded &&
        sortNodes(childNodes).map((child) => (
          <TreeNodeRow
            key={child.path}
            node={child}
            depth={depth + 1}
            deploymentUrl={deploymentUrl}
            workspaceId={workspaceId}
            selectedKey={selectedKey}
            expanded={expanded}
            loadingPaths={loadingPaths}
            childrenByPath={childrenByPath}
            onToggleDir={onToggleDir}
            onPreviewFile={onPreviewFile}
            onRevealPath={onRevealPath}
          />
        ))}
    </div>
  );
}

type AncestorSyncParams = {
  selectedKey: string | null;
  deploymentUrl: string;
  workspaceId: string | null;
  childrenRef: React.RefObject<Record<string, WorkspaceTreeNode[]>>;
  setExpanded: React.Dispatch<React.SetStateAction<Set<string>>>;
  setChildrenByPath: React.Dispatch<
    React.SetStateAction<Record<string, WorkspaceTreeNode[]>>
  >;
};

const useAutoExpandSelectedPath = (params: AncestorSyncParams) => {
  const {
    selectedKey,
    deploymentUrl,
    workspaceId,
    childrenRef,
    setExpanded,
    setChildrenByPath,
  } = params;

  // Auto-expand ancestor directories when the active preview path changes.
  useEffect(() => {
    if (!selectedKey || !deploymentUrl || !workspaceId) return;
    const ancestors = getAncestorDirPaths(selectedKey);
    if (ancestors.length === 0) return;

    setExpanded((prev) => {
      const next = new Set(prev);
      for (const dir of ancestors) next.add(dir);
      return next;
    });

    const missing = ancestors.filter(
      (dir) => childrenRef.current?.[dir] === undefined
    );
    if (missing.length === 0) return;

    let active = true;
    void Promise.all(
      missing.map(async (dir) => {
        try {
          const children = await fetchWorkspaceTree(
            deploymentUrl,
            workspaceId,
            dir
          );
          return [dir, children] as const;
        } catch {
          return null;
        }
      })
    ).then((results) => {
      if (!active) return;
      const updates: Record<string, WorkspaceTreeNode[]> = {};
      for (const entry of results) {
        if (entry) updates[entry[0]] = entry[1];
      }
      if (Object.keys(updates).length > 0) {
        setChildrenByPath((prev) => ({ ...prev, ...updates }));
      }
    });

    return () => {
      active = false;
    };
  }, [
    selectedKey,
    deploymentUrl,
    workspaceId,
    childrenRef,
    setExpanded,
    setChildrenByPath,
  ]);
};

type SilentRefreshParams = {
  refreshToken: number | undefined;
  deploymentUrl: string;
  workspaceId: string | null;
  expandedRef: React.RefObject<Set<string>>;
  setRootNodes: React.Dispatch<React.SetStateAction<WorkspaceTreeNode[]>>;
  setChildrenByPath: React.Dispatch<
    React.SetStateAction<Record<string, WorkspaceTreeNode[]>>
  >;
};

const useSilentTreeRefresh = (params: SilentRefreshParams) => {
  const { refreshToken, deploymentUrl, workspaceId, expandedRef, setRootNodes, setChildrenByPath } = params;
  const lastTokenRef = useRef(refreshToken);

  useEffect(() => {
    if (refreshToken === undefined || refreshToken === lastTokenRef.current) return;
    lastTokenRef.current = refreshToken;
    if (!deploymentUrl || !workspaceId) return;

    let active = true;
    const expandedDirs = Array.from(expandedRef.current ?? []);
    const dirPromises = expandedDirs.map(async (dir) => {
      try {
        return [dir, await fetchWorkspaceTree(deploymentUrl, workspaceId, dir)] as const;
      } catch {
        return null;
      }
    });

    void Promise.all([fetchWorkspaceTree(deploymentUrl, workspaceId), Promise.all(dirPromises)])
      .then(([nextRoot, dirResults]) => {
        if (!active) return;
        setRootNodes(sortNodes(nextRoot));
        const updates: Record<string, WorkspaceTreeNode[]> = {};
        for (const entry of dirResults) {
          if (entry) updates[entry[0]] = entry[1];
        }
        // Replace rather than merge so collapsed directories evict stale listings.
        setChildrenByPath(updates);
      })
      .catch(() => {
        // Silent background refresh fails open to preserve current tree state.
      });

    return () => { active = false; };
  }, [refreshToken, deploymentUrl, workspaceId, expandedRef, setRootNodes, setChildrenByPath]);
};

function FileTreeToolbar(props: {
  canReveal: boolean;
  loadingRoot: boolean;
  onRevealRoot: () => void;
  onRefresh: () => void;
}) {
  const { canReveal, loadingRoot, onRevealRoot, onRefresh } = props;
  const { t } = useLocale();
  const { tw } = useWorkbenchMessages();
  return (
    <div className="flex h-9 shrink-0 items-center justify-between border-b border-line bg-card/60 px-2.5">
      <span className="truncate text-[11px] text-muted-foreground">
        {tw("files.toolbarHint")}
      </span>
      <div className="flex items-center gap-0.5">
        {canReveal && (
          <RevealButton
            label={t("files.revealInFolder")}
            onClick={onRevealRoot}
          />
        )}
        <Button
          type="button"
          variant="ghost"
          size="icon"
          className="h-7 w-7"
          disabled={loadingRoot}
          onClick={onRefresh}
          title={t("files.refresh")}
          aria-label={t("files.refresh")}
        >
          <RefreshCw
            className={loadingRoot ? "h-3.5 w-3.5 animate-spin" : "h-3.5 w-3.5"}
          />
        </Button>
      </div>
    </div>
  );
}

export function WorkspaceFileTree(props: WorkspaceFileTreeProps) {
  const { deploymentUrl, workspaceId, selectedPath, refreshToken, onPreviewFile } = props;
  const { t } = useLocale();
  const { canReveal, revealPath } = useDesktopReveal(deploymentUrl, workspaceId);
  const [rootNodes, setRootNodes] = useState<WorkspaceTreeNode[]>([]);
  const [expanded, setExpanded] = useState<Set<string>>(() => new Set());
  const [childrenByPath, setChildrenByPath] = useState<Record<string, WorkspaceTreeNode[]>>({});
  const [loadingPaths, setLoadingPaths] = useState<Set<string>>(() => new Set());
  const [loadingRoot, setLoadingRoot] = useState(false);
  const [errorMessage, setErrorMessage] = useState<string | null>(null);
  const childrenRef = useRef(childrenByPath);
  childrenRef.current = childrenByPath;
  const expandedRef = useRef(expanded);
  expandedRef.current = expanded;

  const selectedKey = selectedPath ? normalizeRelPath(selectedPath) : null;

  const loadRoot = useCallback(
    async (isActive?: () => boolean) => {
      if (!deploymentUrl || !workspaceId) {
        setRootNodes([]);
        return;
      }
      setLoadingRoot(true);
      setErrorMessage(null);
      setExpanded(new Set());
      setChildrenByPath({});
      try {
        const nodes = await fetchWorkspaceTree(deploymentUrl, workspaceId);
        if (isActive && !isActive()) return;
        setRootNodes(sortNodes(nodes));
      } catch (err) {
        if (isActive && !isActive()) return;
        const msg = err instanceof Error ? err.message : String(err);
        setErrorMessage(t("files.loadFailed", { error: msg }));
      } finally {
        if (!isActive || isActive()) setLoadingRoot(false);
      }
    },
    [deploymentUrl, workspaceId, t]
  );

  useEffect(() => {
    let active = true;
    void loadRoot(() => active);
    return () => { active = false; };
  }, [loadRoot]);

  useAutoExpandSelectedPath({ selectedKey, deploymentUrl, workspaceId, childrenRef, setExpanded, setChildrenByPath });
  useSilentTreeRefresh({ refreshToken, deploymentUrl, workspaceId, expandedRef, setRootNodes, setChildrenByPath });

  const handleToggleDir = async (node: WorkspaceTreeNode) => {
    if (!workspaceId || !deploymentUrl) return;
    const nodeKey = normalizeRelPath(node.path);
    if (expanded.has(nodeKey)) {
      setExpanded((prev) => {
        const next = new Set(prev);
        next.delete(nodeKey);
        return next;
      });
      return;
    }
    setExpanded((prev) => new Set(prev).add(nodeKey));
    if (childrenByPath[nodeKey] !== undefined || node.children) return;
    setLoadingPaths((prev) => new Set(prev).add(nodeKey));
    try {
      const children = await fetchWorkspaceTree(deploymentUrl, workspaceId, node.path);
      setChildrenByPath((prev) => ({ ...prev, [nodeKey]: children }));
    } catch (err) {
      const msg = err instanceof Error ? err.message : String(err);
      setErrorMessage(t("files.loadFailed", { error: msg }));
    } finally {
      setLoadingPaths((prev) => {
        const next = new Set(prev);
        next.delete(nodeKey);
        return next;
      });
    }
  };

  if (!workspaceId) {
    return (
      <div className="flex h-full items-center justify-center p-6 text-center text-xs text-muted-foreground">
        {t("files.noWorkspace")}
      </div>
    );
  }

  return (
    <div className="flex h-full min-h-0 flex-col bg-background">
      <FileTreeToolbar
        canReveal={canReveal}
        loadingRoot={loadingRoot}
        onRevealRoot={() => revealPath()}
        onRefresh={() => { void loadRoot(); }}
      />
      {errorMessage && (
        <p className="px-3 py-2 text-xs text-destructive">{errorMessage}</p>
      )}
      <div className="min-h-0 flex-1 overflow-auto p-1">
        {loadingRoot && rootNodes.length === 0 && (
          <div className="flex items-center justify-center py-8 text-xs text-muted-foreground">
            <Loader2 className="mr-1.5 h-4 w-4 animate-spin" />
            {t("files.loading")}
          </div>
        )}
        {!loadingRoot && rootNodes.length === 0 && !errorMessage && (
          <p className="p-3 text-xs text-muted-foreground">{t("files.empty")}</p>
        )}
        {rootNodes.map((node) => (
          <TreeNodeRow
            key={node.path}
            node={node}
            depth={0}
            deploymentUrl={deploymentUrl}
            workspaceId={workspaceId}
            selectedKey={selectedKey}
            expanded={expanded}
            loadingPaths={loadingPaths}
            childrenByPath={childrenByPath}
            onToggleDir={(target) => { void handleToggleDir(target); }}
            onPreviewFile={onPreviewFile}
            onRevealPath={canReveal ? revealPath : undefined}
          />
        ))}
      </div>
    </div>
  );
}
