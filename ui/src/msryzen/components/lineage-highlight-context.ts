"use client";

import { createContext, useContext } from "react";
import type { RunNodeBadge } from "@/msryzen/types";

export type LineageHighlightState = {
  selectedId: string | null;
  hoveredEdgeId: string | null;
  highlightedNodeIds: ReadonlySet<string>;
  highlightedEdgeIds: ReadonlySet<string>;
  hasHighlight: boolean;
  emphasizedNodeIds: ReadonlySet<string>;
  dimmedNodeIds: ReadonlySet<string>;
  hasOverlayHighlight: boolean;
  nodeBadges: ReadonlyMap<string, RunNodeBadge>;
};

const EMPTY_SET: ReadonlySet<string> = new Set();
const EMPTY_BADGE_MAP: ReadonlyMap<string, RunNodeBadge> = new Map();

export const DEFAULT_LINEAGE_HIGHLIGHT: LineageHighlightState = {
  selectedId: null,
  hoveredEdgeId: null,
  highlightedNodeIds: EMPTY_SET,
  highlightedEdgeIds: EMPTY_SET,
  hasHighlight: false,
  emphasizedNodeIds: EMPTY_SET,
  dimmedNodeIds: EMPTY_SET,
  hasOverlayHighlight: false,
  nodeBadges: EMPTY_BADGE_MAP,
};

// Decouple transient hover/selection styling from React Flow `nodes`/`edges`
// props so hovering never triggers React Flow re-measurement or visibility flicker.
export const LineageHighlightContext = createContext<LineageHighlightState>(
  DEFAULT_LINEAGE_HIGHLIGHT
);

export const useLineageHighlight = (): LineageHighlightState =>
  useContext(LineageHighlightContext);
