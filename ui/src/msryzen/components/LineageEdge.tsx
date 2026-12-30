"use client";

import React, { useId } from "react";
import {
  BaseEdge,
  EdgeLabelRenderer,
  type Edge,
  type EdgeProps,
  getSmoothStepPath,
} from "@xyflow/react";
import { cn } from "@/lib/utils";
import { useLineageMessages } from "@/msryzen/i18n/lineage-messages";
import { useLineageHighlight } from "@/msryzen/components/lineage-highlight-context";

export type LineageEdgeData = {
  inputs: string[];
  label: string;
};

export type LineageFlowEdge = Edge<LineageEdgeData, "lineage">;

type EdgeVisualStyle = {
  strokeColor: string;
  strokeWidth: number;
  opacity: number;
};

const resolveEdgeVisuals = (params: {
  active: boolean;
  dimmed: boolean;
  hasHighlight: boolean;
  hasOverlayHighlight: boolean;
  overlayEmphasized: boolean;
  overlayDimmed: boolean;
}): EdgeVisualStyle => {
  const {
    active,
    dimmed,
    hasHighlight,
    hasOverlayHighlight,
    overlayEmphasized,
    overlayDimmed,
  } = params;
  if (active) {
    return {
      strokeColor: "hsl(var(--primary))",
      strokeWidth: 2.2,
      opacity: 1,
    };
  }
  if (dimmed) {
    return {
      strokeColor: "hsl(var(--muted-foreground))",
      strokeWidth: 1.5,
      opacity: 0.15,
    };
  }
  if (!hasHighlight && hasOverlayHighlight && overlayEmphasized) {
    return { strokeColor: "#0d9488", strokeWidth: 2, opacity: 0.95 };
  }
  if (!hasHighlight && hasOverlayHighlight && overlayDimmed) {
    return {
      strokeColor: "hsl(var(--muted-foreground))",
      strokeWidth: 1.5,
      opacity: 0.35,
    };
  }
  return {
    strokeColor: "hsl(var(--muted-foreground))",
    strokeWidth: 1.5,
    opacity: 0.72,
  };
};

function LineageEdgeComponent(props: EdgeProps<LineageFlowEdge>) {
  const {
    id,
    source,
    target,
    sourceX,
    sourceY,
    targetX,
    targetY,
    sourcePosition,
    targetPosition,
    data,
  } = props;
  const rawMarkerId = useId();
  const markerId = `lineage-arrow-${rawMarkerId.replace(/[^a-zA-Z0-9_-]/g, "")}`;
  const { tl } = useLineageMessages();
  const {
    hoveredEdgeId,
    highlightedEdgeIds,
    hasHighlight,
    emphasizedNodeIds,
    dimmedNodeIds,
    hasOverlayHighlight,
  } = useLineageHighlight();

  const [edgePath, labelX, labelY] = getSmoothStepPath({
    sourceX,
    sourceY,
    sourcePosition,
    targetX,
    targetY,
    targetPosition,
    borderRadius: 10,
  });

  const highlighted = hasHighlight && highlightedEdgeIds.has(id);
  const active = highlighted || id === hoveredEdgeId;
  const overlayEmphasized =
    emphasizedNodeIds.has(target) && !dimmedNodeIds.has(source);
  const overlayDimmed =
    !overlayEmphasized &&
    (dimmedNodeIds.has(source) || dimmedNodeIds.has(target));
  const visuals = resolveEdgeVisuals({
    active,
    dimmed: hasHighlight && !highlighted,
    hasHighlight,
    hasOverlayHighlight,
    overlayEmphasized,
    overlayDimmed,
  });

  const translatedLabel = (data?.inputs ?? [])
    .map((token) => (token === "parent_run" ? tl("edge.parentRun") : token))
    .filter(Boolean)
    .join(", ");

  const showLabel = Boolean(translatedLabel && active);

  return (
    <>
      <defs>
        <marker
          id={markerId}
          viewBox="-10 -10 20 20"
          refX="0"
          refY="0"
          markerWidth="16"
          markerHeight="16"
          markerUnits="userSpaceOnUse"
          orient="auto-start-reverse"
        >
          <polyline
            points="-7,-4.5 0,0 -7,4.5 -7,-4.5"
            stroke={visuals.strokeColor}
            fill={visuals.strokeColor}
            strokeWidth="1.2"
            strokeLinecap="round"
            strokeLinejoin="round"
          />
        </marker>
      </defs>
      <BaseEdge
        id={id}
        path={edgePath}
        markerEnd={`url(#${markerId})`}
        interactionWidth={16}
        style={{
          stroke: visuals.strokeColor,
          strokeWidth: visuals.strokeWidth,
          opacity: visuals.opacity,
          transition: "opacity 150ms ease, stroke-width 150ms ease",
        }}
      />
      {showLabel && (
        <EdgeLabelRenderer>
          <div
            style={{
              zIndex: 20,
              transform: `translate(-50%, -100%) translate(${labelX}px, ${labelY - 8}px)`,
            }}
            title={translatedLabel}
            className={cn(
              "nodrag nopan absolute max-w-[130px] truncate rounded-full border border-line-strong bg-card px-2 py-0.5 font-mono text-[10px] font-medium leading-tight text-foreground shadow-sm transition-opacity duration-150",
              highlighted ? "pointer-events-auto" : "pointer-events-none"
            )}
          >
            {translatedLabel}
          </div>
        </EdgeLabelRenderer>
      )}
    </>
  );
}

export const LineageEdge = React.memo(LineageEdgeComponent);
