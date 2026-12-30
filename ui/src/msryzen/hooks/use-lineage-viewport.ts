"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useNodesInitialized, useReactFlow } from "@xyflow/react";
import type { LineageFlowNode } from "@/msryzen/lib/lineage-flow-elements";
import { LINEAGE_FIT_VIEW_OPTIONS } from "@/msryzen/lib/lineage-layout";

export type CanvasViewportSyncParams = {
  containerRef: React.RefObject<HTMLDivElement | null>;
  flowNodes: LineageFlowNode[];
  pendingFocusId: string | null;
  resetFitVersion: number;
  isActive: boolean;
  onFocusHandled: () => void;
};

type ResizeSyncState = {
  isActive: boolean;
  nodesInitialized: boolean;
  nodeCount: number;
  pendingFocusId: string | null;
};

type ResizeRefitParams = {
  containerRef: React.RefObject<HTMLDivElement | null>;
  syncStateRef: React.RefObject<ResizeSyncState>;
  lastFittedSizeRef: React.MutableRefObject<{
    width: number;
    height: number;
  } | null>;
  userMovedViewportRef: React.MutableRefObject<boolean>;
  suppressResizeFitUntilRef: React.MutableRefObject<number>;
  onContainerReady: () => void;
  onRefit: (duration: number) => void;
};

const useContainerResizeRefit = (params: ResizeRefitParams) => {
  const {
    containerRef,
    syncStateRef,
    lastFittedSizeRef,
    userMovedViewportRef,
    suppressResizeFitUntilRef,
    onContainerReady,
    onRefit,
  } = params;

  useEffect(() => {
    const el = containerRef.current;
    if (!el || typeof ResizeObserver === "undefined") return;
    let timer: number | null = null;
    let rafId = 0;

    const observer = new ResizeObserver((entries) => {
      const rect = entries[0]?.contentRect;
      if (!rect || rect.width < 40 || rect.height < 40) return;
      onContainerReady();
      const cur = syncStateRef.current;
      const prev = lastFittedSizeRef.current;
      if (!prev || !cur.isActive || !cur.nodesInitialized || cur.nodeCount === 0) {
        return;
      }
      // Compare against last fitted size so smooth incremental resizes accumulate.
      const deltaW = Math.abs(prev.width - rect.width);
      const deltaH = Math.abs(prev.height - rect.height);
      if (deltaW < 8 && deltaH < 8) return;
      if (
        userMovedViewportRef.current ||
        cur.pendingFocusId ||
        Date.now() < suppressResizeFitUntilRef.current
      ) {
        return;
      }
      if (timer !== null) window.clearTimeout(timer);
      timer = window.setTimeout(() => {
        if (
          userMovedViewportRef.current ||
          Date.now() < suppressResizeFitUntilRef.current
        ) {
          return;
        }
        rafId = window.requestAnimationFrame(() => onRefit(200));
      }, 120);
    });

    observer.observe(el);
    return () => {
      observer.disconnect();
      if (timer !== null) window.clearTimeout(timer);
      if (rafId) window.cancelAnimationFrame(rafId);
    };
  }, [
    containerRef,
    syncStateRef,
    lastFittedSizeRef,
    userMovedViewportRef,
    suppressResizeFitUntilRef,
    onContainerReady,
    onRefit,
  ]);
};

export const useCanvasViewportSync = (params: CanvasViewportSyncParams) => {
  const {
    containerRef,
    flowNodes,
    pendingFocusId,
    resetFitVersion,
    isActive,
    onFocusHandled,
  } = params;
  const { fitView } = useReactFlow();
  const nodesInitialized = useNodesInitialized();
  const [containerReady, setContainerReady] = useState(false);
  const lastFittedSizeRef = useRef<{ width: number; height: number } | null>(
    null
  );
  const lastFittedSignatureRef = useRef<string | null>(null);
  const userMovedViewportRef = useRef(false);
  const handledResetVersionRef = useRef(0);
  const suppressResizeFitUntilRef = useRef(0);

  const graphSignature = useMemo(
    () =>
      flowNodes
        .map((node) => `${node.id}@${node.position.x},${node.position.y}`)
        .join("|"),
    [flowNodes]
  );

  const syncStateRef = useRef<ResizeSyncState>({
    isActive,
    nodesInitialized,
    nodeCount: flowNodes.length,
    pendingFocusId,
  });
  syncStateRef.current = { isActive, nodesInitialized, nodeCount: flowNodes.length, pendingFocusId };

  const runMeasuredFit = useCallback(
    (duration: number) => {
      const rect = containerRef.current?.getBoundingClientRect();
      if (!rect || rect.width < 40 || rect.height < 40) return;
      lastFittedSizeRef.current = { width: rect.width, height: rect.height };
      void fitView({ ...LINEAGE_FIT_VIEW_OPTIONS, duration });
    },
    [containerRef, fitView]
  );

  const handleContainerReady = useCallback(() => setContainerReady(true), []);
  const handleUserMoveStart = useCallback((event: unknown) => {
    if (event) userMovedViewportRef.current = true;
  }, []);
  const handleManualFitView = useCallback(() => {
    userMovedViewportRef.current = false;
    runMeasuredFit(250);
  }, [runMeasuredFit]);

  useContainerResizeRefit({
    containerRef,
    syncStateRef,
    lastFittedSizeRef,
    userMovedViewportRef,
    suppressResizeFitUntilRef,
    onContainerReady: handleContainerReady,
    onRefit: runMeasuredFit,
  });

  // Wait two frames after layout/activation so React Flow's own ResizeObserver
  // updates store dimensions before fitting and centering the full DAG.
  useEffect(() => {
    if (flowNodes.length === 0) {
      lastFittedSignatureRef.current = null;
      return;
    }
    if (!isActive || !nodesInitialized || pendingFocusId) return;
    if (lastFittedSignatureRef.current === graphSignature) return;
    const rect = containerRef.current?.getBoundingClientRect();
    if (!rect || rect.width < 40 || rect.height < 40) return;

    let innerRaf = 0;
    const outerRaf = window.requestAnimationFrame(() => {
      innerRaf = window.requestAnimationFrame(() => {
        userMovedViewportRef.current = false;
        lastFittedSignatureRef.current = graphSignature;
        runMeasuredFit(180);
      });
    });
    return () => {
      window.cancelAnimationFrame(outerRaf);
      if (innerRaf) window.cancelAnimationFrame(innerRaf);
    };
  }, [flowNodes.length, graphSignature, isActive, nodesInitialized, pendingFocusId, containerReady, containerRef, runMeasuredFit]);

  useEffect(() => {
    if (!isActive || !pendingFocusId || !nodesInitialized) return;
    if (!flowNodes.some((node) => node.id === pendingFocusId)) return;
    const rect = containerRef.current?.getBoundingClientRect();
    if (!rect || rect.width < 40 || rect.height < 40) return;

    const rafId = window.requestAnimationFrame(() => {
      // Mark current signature fitted and suppress transient dock-resize refit
      // so focus zoom stays centered on the target node.
      lastFittedSignatureRef.current = graphSignature;
      lastFittedSizeRef.current = { width: rect.width, height: rect.height };
      suppressResizeFitUntilRef.current = Date.now() + 450;
      void fitView({ nodes: [{ id: pendingFocusId }], padding: 0.4, duration: 300, maxZoom: 1 });
      onFocusHandled();
    });
    return () => window.cancelAnimationFrame(rafId);
  }, [isActive, pendingFocusId, nodesInitialized, flowNodes, graphSignature, containerReady, containerRef, fitView, onFocusHandled]);

  useEffect(() => {
    if (resetFitVersion === 0 || !nodesInitialized) return;
    if (handledResetVersionRef.current === resetFitVersion) return;
    handledResetVersionRef.current = resetFitVersion;
    const rafId = window.requestAnimationFrame(() => {
      userMovedViewportRef.current = false;
      runMeasuredFit(250);
    });
    return () => window.cancelAnimationFrame(rafId);
  }, [resetFitVersion, nodesInitialized, runMeasuredFit]);

  return { handleUserMoveStart, handleManualFitView };
};
