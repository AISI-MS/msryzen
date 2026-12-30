"use client";

import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  Background,
  BackgroundVariant,
  MiniMap,
  Panel,
  ReactFlow,
  ReactFlowProvider,
} from "@xyflow/react";
import "@xyflow/react/dist/style.css";
import { cn } from "@/lib/utils";
import { useLineageMessages } from "@/msryzen/i18n/lineage-messages";
import {
  LineageBatchGroupNode,
  LineageBatchNode,
} from "@/msryzen/components/LineageBatchNode";
import {
  LineageFloatingToolbar,
  LineageStatusFilterBar,
} from "@/msryzen/components/LineageCanvasControls";
import {
  LineageEdge,
  type LineageFlowEdge,
} from "@/msryzen/components/LineageEdge";
import { LineageRunNode } from "@/msryzen/components/LineageRunNode";
import {
  LineageHighlightContext,
  type LineageHighlightState,
} from "@/msryzen/components/lineage-highlight-context";
import { useCanvasViewportSync } from "@/msryzen/hooks/use-lineage-viewport";
import {
  type LineageFlowNode,
  miniMapNodeColor,
  toReactFlowElements,
} from "@/msryzen/lib/lineage-flow-elements";
import { LINEAGE_FIT_VIEW_OPTIONS } from "@/msryzen/lib/lineage-layout";
import {
  batchGroupId,
  batchNodeId,
  buildLineageViewGraph,
  computeHighlightedLineage,
  isBatchCollapsed,
  type LineageStatusFilter,
  resolveFocusTarget,
} from "@/msryzen/lib/lineage-view";
import type { LineageGraph, RunHighlightOverlay, RunNodeBadge } from "@/msryzen/types";

const EMPTY_RUN_SET: ReadonlySet<string> = new Set();
const EMPTY_BADGE_MAP: ReadonlyMap<string, RunNodeBadge> = new Map();

// Keep all key run nodes plus their upstream DAG ancestors so the key-path view
// preserves truthful file dependencies while folding intermediate exploration trials.
const collectKeyPathIds = (
  data: LineageGraph | undefined,
  keyRunIds: ReadonlySet<string> | undefined
): Set<string> => {
  const kept = new Set<string>();
  if (!data || !keyRunIds || keyRunIds.size === 0) return kept;
  const nodeIds = new Set(data.nodes.map((node) => node.run_id));
  const parentsByTarget = new Map<string, string[]>();
  for (const edge of data.edges) {
    const list = parentsByTarget.get(edge.target) ?? [];
    list.push(edge.source);
    parentsByTarget.set(edge.target, list);
  }
  const queue: string[] = [];
  for (const id of keyRunIds) {
    if (nodeIds.has(id) && !kept.has(id)) {
      kept.add(id);
      queue.push(id);
    }
  }
  while (queue.length > 0) {
    const cur = queue.shift()!;
    for (const parentId of parentsByTarget.get(cur) ?? []) {
      if (nodeIds.has(parentId) && !kept.has(parentId)) {
        kept.add(parentId);
        queue.push(parentId);
      }
    }
  }
  return kept;
};

const filterGraphToRunIds = (
  data: LineageGraph | undefined,
  keptIds: ReadonlySet<string>
): LineageGraph | undefined => {
  if (!data) return undefined;
  return {
    nodes: data.nodes.filter((node) => keptIds.has(node.run_id)),
    edges: data.edges.filter(
      (edge) => keptIds.has(edge.source) && keptIds.has(edge.target)
    ),
  };
};

export type LineageEmptyNotice = {
  message: string;
  isError?: boolean;
};

type LineageGraphCanvasProps = {
  data: LineageGraph | undefined;
  selectedId: string | null;
  focusRunId?: string | null;
  runHighlight?: RunHighlightOverlay | null;
  emptyNotice?: LineageEmptyNotice | null;
  isActive?: boolean;
  onSelectNode: (runId: string | null) => void;
  onClearFocusRun?: () => void;
};

const NODE_TYPES = {
  run: LineageRunNode,
  batch: LineageBatchNode,
  batchGroup: LineageBatchGroupNode,
};

const EDGE_TYPES = {
  lineage: LineageEdge,
};

const resolveActiveHighlightId = (
  hoveredId: string | null,
  selectedId: string | null,
  viewGraph: ReturnType<typeof buildLineageViewGraph>
): string | null => {
  if (hoveredId) {
    const hoveredExists =
      viewGraph.runs.some((run) => run.id === hoveredId) ||
      viewGraph.batches.some((batch) => batch.id === hoveredId);
    if (hoveredExists) return hoveredId;
  }
  if (!selectedId) return null;
  if (viewGraph.runs.some((run) => run.id === selectedId)) return selectedId;
  const owner = viewGraph.batches.find((batch) =>
    batch.members.some((member) => member.run_id === selectedId)
  );
  return owner ? owner.id : null;
};

const useKeyPathFilter = (
  data: LineageGraph | undefined,
  keyRunIds: ReadonlySet<string> | undefined
) => {
  const [keyPathOnly, setKeyPathOnly] = useState(false);
  const keyPathIds = useMemo(
    () => collectKeyPathIds(data, keyRunIds),
    [data, keyRunIds]
  );
  const totalRunCount = data?.nodes.length ?? 0;
  const hasCollapsibleKeyPath =
    keyPathIds.size > 0 && keyPathIds.size < totalRunCount;
  const effectiveKeyPathOnly = keyPathOnly && hasCollapsibleKeyPath;
  const effectiveData = useMemo(
    () =>
      effectiveKeyPathOnly ? filterGraphToRunIds(data, keyPathIds) : data,
    [data, effectiveKeyPathOnly, keyPathIds]
  );
  return {
    keyPathIds,
    totalRunCount,
    hasCollapsibleKeyPath,
    effectiveKeyPathOnly,
    effectiveData,
    setKeyPathOnly,
    toggleKeyPathOnly: useCallback(() => setKeyPathOnly((prev) => !prev), []),
  };
};

const useBatchCollapseState = () => {
  const [collapsedBatches, setCollapsedBatches] = useState<Set<string>>(
    () => new Set()
  );
  const [expandedBatches, setExpandedBatches] = useState<Set<string>>(
    () => new Set()
  );
  const batchStateRef = useRef({ collapsedBatches, expandedBatches });
  batchStateRef.current = { collapsedBatches, expandedBatches };

  const handleExpandBatch = useCallback((batchId: string) => {
    setCollapsedBatches((prev) => {
      if (!prev.has(batchId)) return prev;
      const next = new Set(prev);
      next.delete(batchId);
      return next;
    });
    setExpandedBatches((prev) =>
      prev.has(batchId) ? prev : new Set(prev).add(batchId)
    );
  }, []);

  const handleCollapseBatch = useCallback((batchId: string) => {
    setExpandedBatches((prev) => {
      if (!prev.has(batchId)) return prev;
      const next = new Set(prev);
      next.delete(batchId);
      return next;
    });
    setCollapsedBatches((prev) =>
      prev.has(batchId) ? prev : new Set(prev).add(batchId)
    );
  }, []);

  const resetBatches = useCallback(() => {
    setCollapsedBatches(new Set());
    setExpandedBatches(new Set());
  }, []);

  return {
    collapsedBatches,
    expandedBatches,
    batchStateRef,
    setCollapsedBatches,
    setExpandedBatches,
    handleExpandBatch,
    handleCollapseBatch,
    resetBatches,
  };
};

const useFocusRunSync = (params: {
  focusRunId: string | null | undefined;
  data: LineageGraph | undefined;
  effectiveKeyPathOnly: boolean;
  keyPathIds: ReadonlySet<string>;
  batchStateRef: React.MutableRefObject<{
    collapsedBatches: Set<string>;
    expandedBatches: Set<string>;
  }>;
  setStatusFilter: (next: LineageStatusFilter) => void;
  setKeyPathOnly: (next: boolean) => void;
  setPendingFocusId: (id: string | null) => void;
  handleExpandBatch: (batchId: string) => void;
  onSelectNode: (runId: string | null) => void;
}) => {
  const {
    focusRunId,
    data,
    effectiveKeyPathOnly,
    keyPathIds,
    batchStateRef,
    setStatusFilter,
    setKeyPathOnly,
    setPendingFocusId,
    handleExpandBatch,
    onSelectNode,
  } = params;
  const handledFocusRunRef = useRef<string | null>(null);

  useEffect(() => {
    if (!focusRunId) {
      handledFocusRunRef.current = null;
      return;
    }
    if (!data || handledFocusRunRef.current === focusRunId) return;
    const target = resolveFocusTarget(data, focusRunId);
    if (!target) return;
    handledFocusRunRef.current = focusRunId;
    setStatusFilter("all");
    if (effectiveKeyPathOnly && !keyPathIds.has(focusRunId)) {
      setKeyPathOnly(false);
    }
    if (target.kind === "run") {
      if (target.batchId) handleExpandBatch(target.batchId);
      onSelectNode(target.runId);
      setPendingFocusId(target.runId);
      return;
    }
    const memberCount = data.nodes.filter(
      (node) => node.batch_id === target.batchId
    ).length;
    const collapsed = isBatchCollapsed(
      target.batchId,
      memberCount,
      batchStateRef.current
    );
    setPendingFocusId(
      collapsed ? batchNodeId(target.batchId) : batchGroupId(target.batchId)
    );
  }, [
    focusRunId,
    data,
    effectiveKeyPathOnly,
    keyPathIds,
    batchStateRef,
    setStatusFilter,
    setKeyPathOnly,
    setPendingFocusId,
    handleExpandBatch,
    onSelectNode,
  ]);
};

const useLineageCanvasState = (props: LineageGraphCanvasProps) => {
  const { data, selectedId, focusRunId, runHighlight, onSelectNode } = props;
  const [statusFilter, setStatusFilter] = useState<LineageStatusFilter>("all");
  const [hoveredId, setHoveredId] = useState<string | null>(null);
  const [hoveredEdgeId, setHoveredEdgeId] = useState<string | null>(null);
  const [pendingFocusId, setPendingFocusId] = useState<string | null>(null);
  const [resetFitVersion, setResetFitVersion] = useState(0);
  const batches = useBatchCollapseState();
  const {
    collapsedBatches,
    expandedBatches,
    batchStateRef,
    setCollapsedBatches,
    setExpandedBatches,
    handleExpandBatch,
    handleCollapseBatch,
    resetBatches,
  } = batches;
  const keyPath = useKeyPathFilter(data, runHighlight?.keyRunIds);
  const {
    keyPathIds,
    totalRunCount,
    hasCollapsibleKeyPath,
    effectiveKeyPathOnly,
    effectiveData,
    setKeyPathOnly,
    toggleKeyPathOnly,
  } = keyPath;

  const viewGraph = useMemo(
    () =>
      buildLineageViewGraph(effectiveData, {
        statusFilter,
        collapsedBatches,
        expandedBatches,
      }),
    [effectiveData, statusFilter, collapsedBatches, expandedBatches]
  );

  const handleToggleAllBatches = useCallback(() => {
    if (viewGraph.hasCollapsedBatches) {
      setCollapsedBatches(new Set());
      setExpandedBatches(new Set(viewGraph.batchIds));
    } else {
      setExpandedBatches(new Set());
      setCollapsedBatches(new Set(viewGraph.batchIds));
    }
  }, [
    viewGraph.hasCollapsedBatches,
    viewGraph.batchIds,
    setCollapsedBatches,
    setExpandedBatches,
  ]);

  const handleResetLayout = useCallback(() => {
    setKeyPathOnly(false);
    resetBatches();
    setResetFitVersion((prev) => prev + 1);
  }, [setKeyPathOnly, resetBatches]);

  useEffect(() => {
    setHoveredId(null);
  }, [expandedBatches, collapsedBatches, statusFilter, effectiveKeyPathOnly]);

  const activeHighlightId = useMemo(
    () => resolveActiveHighlightId(hoveredId, selectedId, viewGraph),
    [hoveredId, selectedId, viewGraph]
  );

  const { highlightedNodeIds, highlightedEdgeIds } = useMemo(
    () => computeHighlightedLineage(activeHighlightId, viewGraph.edges),
    [activeHighlightId, viewGraph.edges]
  );

  const { nodes: flowNodes, edges: flowEdges } = useMemo(
    () =>
      toReactFlowElements({
        viewGraph,
        onExpandBatch: handleExpandBatch,
        onCollapseBatch: handleCollapseBatch,
      }),
    [viewGraph, handleExpandBatch, handleCollapseBatch]
  );

  const highlightState = useMemo<LineageHighlightState>(() => {
    const emphasized = runHighlight?.emphasizedRunIds ?? EMPTY_RUN_SET;
    const dimmed = runHighlight?.dimmedRunIds ?? EMPTY_RUN_SET;
    const nodeBadges = runHighlight?.nodeBadges ?? EMPTY_BADGE_MAP;
    return {
      selectedId,
      hoveredEdgeId,
      highlightedNodeIds,
      highlightedEdgeIds,
      hasHighlight: Boolean(activeHighlightId),
      emphasizedNodeIds: emphasized,
      dimmedNodeIds: dimmed,
      hasOverlayHighlight: emphasized.size > 0 || dimmed.size > 0,
      nodeBadges,
    };
  }, [
    selectedId,
    hoveredEdgeId,
    highlightedNodeIds,
    highlightedEdgeIds,
    activeHighlightId,
    runHighlight,
  ]);

  useFocusRunSync({
    focusRunId,
    data,
    effectiveKeyPathOnly,
    keyPathIds,
    batchStateRef,
    setStatusFilter,
    setKeyPathOnly,
    setPendingFocusId,
    handleExpandBatch,
    onSelectNode,
  });

  return {
    statusFilter,
    setStatusFilter,
    hasCollapsibleKeyPath,
    effectiveKeyPathOnly,
    keyPathCount: keyPathIds.size,
    totalRunCount,
    toggleKeyPathOnly,
    setHoveredId,
    setHoveredEdgeId,
    pendingFocusId,
    setPendingFocusId,
    resetFitVersion,
    viewGraph,
    flowNodes,
    flowEdges,
    highlightState,
    handleExpandBatch,
    handleToggleAllBatches,
    handleResetLayout,
  };
};

function LineageGraphCanvasInner(props: LineageGraphCanvasProps) {
  const { data, emptyNotice, isActive = true, onSelectNode, onClearFocusRun } =
    props;
  const { tl } = useLineageMessages();
  const containerRef = useRef<HTMLDivElement>(null);
  const {
    statusFilter,
    setStatusFilter,
    hasCollapsibleKeyPath,
    effectiveKeyPathOnly,
    keyPathCount,
    totalRunCount,
    toggleKeyPathOnly,
    setHoveredId,
    setHoveredEdgeId,
    pendingFocusId,
    setPendingFocusId,
    resetFitVersion,
    viewGraph,
    flowNodes,
    flowEdges,
    highlightState,
    handleExpandBatch,
    handleToggleAllBatches,
    handleResetLayout,
  } = useLineageCanvasState(props);

  const handleFocusHandled = useCallback(() => {
    setPendingFocusId(null);
    onClearFocusRun?.();
  }, [onClearFocusRun, setPendingFocusId]);

  const { handleUserMoveStart, handleManualFitView } = useCanvasViewportSync({
    containerRef,
    flowNodes,
    pendingFocusId,
    resetFitVersion,
    isActive,
    onFocusHandled: handleFocusHandled,
  });

  const hasAnyRuns = (data?.nodes.length ?? 0) > 0;
  const noFilterMatches = hasAnyRuns && flowNodes.length === 0;
  const centerNotice =
    emptyNotice ??
    (noFilterMatches ? { message: tl("toolbar.noMatch") } : null);

  return (
    <div
      ref={containerRef}
      className="relative min-h-[240px] flex-1 bg-surface/60"
    >
      <LineageHighlightContext.Provider value={highlightState}>
        <ReactFlow<LineageFlowNode, LineageFlowEdge>
        nodes={flowNodes}
        edges={flowEdges}
        nodeTypes={NODE_TYPES}
        edgeTypes={EDGE_TYPES}
        nodesDraggable={false}
        nodesConnectable={false}
        elementsSelectable
        panOnScroll
        zoomOnPinch
        minZoom={0.08}
        maxZoom={2}
        fitViewOptions={LINEAGE_FIT_VIEW_OPTIONS}
        proOptions={{ hideAttribution: true }}
        onMoveStart={handleUserMoveStart}
        onNodeMouseEnter={(_, node) => {
          if (node.type !== "batchGroup") setHoveredId(node.id);
        }}
        onNodeMouseLeave={() => setHoveredId(null)}
        onEdgeMouseEnter={(_, edge) => setHoveredEdgeId(edge.id)}
        onEdgeMouseLeave={() => setHoveredEdgeId(null)}
        onNodeClick={(_, node) => {
          if (node.type === "run") onSelectNode(node.id);
          else if (node.type === "batch") handleExpandBatch(node.data.batchId);
        }}
        onPaneClick={() => onSelectNode(null)}
      >
        <Background
          variant={BackgroundVariant.Dots}
          gap={20}
          size={1}
          color="hsl(var(--muted-foreground) / 0.28)"
        />
        {hasAnyRuns && (
          <Panel position="top-left">
            <LineageStatusFilterBar
              filter={statusFilter}
              counts={viewGraph.statusCounts}
              onChange={setStatusFilter}
              showKeyPathToggle={hasCollapsibleKeyPath}
              keyPathOnly={effectiveKeyPathOnly}
              keyPathCount={keyPathCount}
              totalRunCount={totalRunCount}
              onToggleKeyPath={toggleKeyPathOnly}
            />
          </Panel>
        )}
        <Panel position="top-right">
          <LineageFloatingToolbar
            hasBatches={viewGraph.batchIds.length > 0}
            hasCollapsedBatches={viewGraph.hasCollapsedBatches}
            onFitView={handleManualFitView}
            onToggleAllBatches={handleToggleAllBatches}
            onResetLayout={handleResetLayout}
          />
        </Panel>
        {flowNodes.length > 0 && (
          <MiniMap<LineageFlowNode>
            pannable
            zoomable
            nodeColor={miniMapNodeColor}
            maskColor="hsl(var(--background) / 0.72)"
            className="!rounded-lg !border !border-line !bg-card/90 !shadow-sm"
            style={{ width: 132, height: 84 }}
          />
        )}
        </ReactFlow>
      </LineageHighlightContext.Provider>

      {centerNotice && (
        <div className="pointer-events-none absolute inset-0 z-10 flex items-center justify-center p-6">
          <div
            className={cn(
              "max-w-sm rounded-xl border px-4 py-3 text-center text-xs shadow-sm backdrop-blur-sm",
              centerNotice.isError
                ? "border-danger/40 bg-danger-soft text-danger"
                : "border-line bg-card/95 text-muted-foreground"
            )}
          >
            {centerNotice.message}
          </div>
        </div>
      )}
    </div>
  );
}

export function LineageGraphCanvas(props: LineageGraphCanvasProps) {
  return (
    <ReactFlowProvider>
      <LineageGraphCanvasInner {...props} />
    </ReactFlowProvider>
  );
}
