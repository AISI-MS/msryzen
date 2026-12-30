import type { RunEdge, RunNode } from "@/msryzen/types";

export const RUN_NODE_WIDTH = 264;
export const RUN_NODE_HEIGHT = 112;
export const BATCH_NODE_WIDTH = 264;
export const BATCH_NODE_HEIGHT = 124;

export const GROUP_PAD_X = 16;
export const GROUP_PAD_TOP = 38;
export const GROUP_PAD_BOTTOM = 16;
export const COL_GAP = 152;
export const ROW_GAP = 22;

export const LINEAGE_FIT_VIEW_OPTIONS = {
  padding: 0.18,
  maxZoom: 1,
} as const;

const CANVAS_PAD_X = 32;
const CANVAS_PAD_Y = 32;
const COMPONENT_GAP = 44;
const BARYCENTER_PASSES = 3;

const parseStartedAtMs = (value: string | null | undefined): number | null => {
  if (!value) return null;
  const parsed = Date.parse(value);
  return Number.isFinite(parsed) ? parsed : null;
};

export const getUnitStartMs = (unit: LayoutUnit): number | null => {
  if (unit.kind === "run") return parseStartedAtMs(unit.run.started_at);
  let earliest: number | null = null;
  for (const member of unit.members) {
    const ms = parseStartedAtMs(member.started_at);
    if (ms !== null && (earliest === null || ms < earliest)) {
      earliest = ms;
    }
  }
  return earliest;
};

export const compareUnitsChronologically = (
  a: LayoutUnit,
  b: LayoutUnit
): number => {
  const aMs = getUnitStartMs(a);
  const bMs = getUnitStartMs(b);
  if (aMs !== null && bMs !== null && aMs !== bMs) return aMs - bMs;
  if (aMs !== null && bMs === null) return -1;
  if (aMs === null && bMs !== null) return 1;
  return a.id.localeCompare(b.id);
};

export type LayoutUnit =
  | {
      kind: "run";
      id: string;
      run: RunNode;
      width: number;
      height: number;
    }
  | {
      kind: "batch";
      id: string;
      batchId: string;
      members: RunNode[];
      width: number;
      height: number;
    }
  | {
      kind: "batchGroup";
      id: string;
      batchId: string;
      members: RunNode[];
      width: number;
      height: number;
    };

export type PlacedUnit = {
  unit: LayoutUnit;
  x: number;
  y: number;
};

// Assign columns strictly by DAG topological depth (roots at 0, children at max(parent) + 1)
// so unrelated serial runs never stretch into a 1D chain with edges crossing behind sibling nodes.
export const assignUnitColumns = (
  units: LayoutUnit[],
  edges: RunEdge[],
  runToUnitId: Map<string, string>
): Map<string, number> => {
  const parents = new Map<string, Set<string>>();
  for (const unit of units) {
    parents.set(unit.id, new Set<string>());
  }
  for (const edge of edges) {
    const srcUnit = runToUnitId.get(edge.source);
    const tgtUnit = runToUnitId.get(edge.target);
    if (srcUnit && tgtUnit && srcUnit !== tgtUnit) {
      parents.get(tgtUnit)?.add(srcUnit);
    }
  }

  const cols = new Map<string, number>();
  const visiting = new Set<string>();
  const resolveCol = (id: string): number => {
    const cached = cols.get(id);
    if (cached !== undefined) return cached;
    if (visiting.has(id)) return 0;
    visiting.add(id);
    let depth = 0;
    for (const parentId of parents.get(id) ?? []) {
      const parentNext = resolveCol(parentId) + 1;
      if (parentNext > depth) depth = parentNext;
    }
    visiting.delete(id);
    cols.set(id, depth);
    return depth;
  };

  for (const unit of units) {
    resolveCol(unit.id);
  }
  return cols;
};

const buildUnitAdjacency = (
  edges: RunEdge[],
  runToUnitId: Map<string, string>
) => {
  const prev = new Map<string, Set<string>>();
  const next = new Map<string, Set<string>>();
  for (const edge of edges) {
    const src = runToUnitId.get(edge.source);
    const tgt = runToUnitId.get(edge.target);
    if (!src || !tgt || src === tgt) continue;
    const prevSet = prev.get(tgt) ?? new Set<string>();
    prevSet.add(src);
    prev.set(tgt, prevSet);
    const nextSet = next.get(src) ?? new Set<string>();
    nextSet.add(tgt);
    next.set(src, nextSet);
  }
  return { prev, next };
};

const barycenterScore = (
  id: string,
  neighbors: Map<string, Set<string>>,
  orderIndex: Map<string, number>,
  fallback: number
): number => {
  const set = neighbors.get(id);
  if (!set || set.size === 0) return fallback;
  let sum = 0;
  let count = 0;
  for (const neighbor of set) {
    const idx = orderIndex.get(neighbor);
    if (idx !== undefined) {
      sum += idx;
      count += 1;
    }
  }
  return count > 0 ? sum / count : fallback;
};

// Reduces edge crossings across layered columns via alternating forward/backward barycenter sweeps.
export const orderColumnsByBarycenter = (
  columns: LayoutUnit[][],
  edges: RunEdge[],
  runToUnitId: Map<string, string>
): void => {
  const { prev, next } = buildUnitAdjacency(edges, runToUnitId);
  const buildOrderIndex = (): Map<string, number> => {
    const map = new Map<string, number>();
    for (const col of columns) {
      col.forEach((unit, idx) => map.set(unit.id, idx));
    }
    return map;
  };

  const sortColumn = (
    col: LayoutUnit[],
    neighbors: Map<string, Set<string>>,
    order: Map<string, number>
  ) => {
    const scored = col.map((unit, idx) => ({
      unit,
      score: barycenterScore(unit.id, neighbors, order, idx),
      idx,
    }));
    scored.sort((a, b) => a.score - b.score || a.idx - b.idx);
    col.splice(0, col.length, ...scored.map((item) => item.unit));
  };

  for (let pass = 0; pass < BARYCENTER_PASSES; pass += 1) {
    for (let c = 1; c < columns.length; c += 1) {
      sortColumn(columns[c], prev, buildOrderIndex());
    }
    for (let c = columns.length - 2; c >= 0; c -= 1) {
      sortColumn(columns[c], next, buildOrderIndex());
    }
  }
};

const collectComponentCluster = (
  startId: string,
  unitById: Map<string, LayoutUnit>,
  undirected: Map<string, Set<string>>,
  visited: Set<string>
): LayoutUnit[] => {
  const queue = [startId];
  const cluster: LayoutUnit[] = [];
  visited.add(startId);
  while (queue.length > 0) {
    const currentId = queue.shift()!;
    const current = unitById.get(currentId);
    if (current) cluster.push(current);
    for (const neighborId of undirected.get(currentId) ?? []) {
      if (visited.has(neighborId)) continue;
      visited.add(neighborId);
      queue.push(neighborId);
    }
  }
  cluster.sort(compareUnitsChronologically);
  return cluster;
};

// Partition into weakly connected DAG clusters ordered top-to-bottom by earliest run timestamp.
const partitionComponents = (
  units: LayoutUnit[],
  edges: RunEdge[],
  runToUnitId: Map<string, string>
): LayoutUnit[][] => {
  const unitById = new Map<string, LayoutUnit>();
  const undirected = new Map<string, Set<string>>();
  for (const unit of units) {
    unitById.set(unit.id, unit);
    undirected.set(unit.id, new Set<string>());
  }
  for (const edge of edges) {
    const src = runToUnitId.get(edge.source);
    const tgt = runToUnitId.get(edge.target);
    if (!src || !tgt || src === tgt) continue;
    undirected.get(src)?.add(tgt);
    undirected.get(tgt)?.add(src);
  }

  const visited = new Set<string>();
  const components: LayoutUnit[][] = [];
  for (const unit of units) {
    if (visited.has(unit.id)) continue;
    components.push(
      collectComponentCluster(unit.id, unitById, undirected, visited)
    );
  }

  components.sort((a, b) => compareUnitsChronologically(a[0], b[0]));
  return components;
};

const computeGlobalColumnGeometry = (
  units: LayoutUnit[],
  unitColumns: Map<string, number>
): { colWidths: number[]; colOffsets: number[] } => {
  const maxCol = Array.from(unitColumns.values()).reduce(
    (a, b) => Math.max(a, b),
    -1
  );
  const colCount = Math.max(0, maxCol + 1);
  const colWidths = Array.from({ length: colCount }, () => 0);
  for (const unit of units) {
    const col = unitColumns.get(unit.id) ?? 0;
    colWidths[col] = Math.max(colWidths[col], unit.width);
  }
  const colOffsets = Array.from({ length: colCount }, () => CANVAS_PAD_X);
  let cursorX = CANVAS_PAD_X;
  for (let c = 0; c < colCount; c += 1) {
    colOffsets[c] = cursorX;
    cursorX += colWidths[c] + COL_GAP;
  }
  return { colWidths, colOffsets };
};

const placeComponentBand = (params: {
  cluster: LayoutUnit[];
  unitColumns: Map<string, number>;
  colWidths: number[];
  colOffsets: number[];
  bandTopY: number;
  edges: RunEdge[];
  runToUnitId: Map<string, string>;
}): { placed: PlacedUnit[]; bandHeight: number } => {
  const {
    cluster,
    unitColumns,
    colWidths,
    colOffsets,
    bandTopY,
    edges,
    runToUnitId,
  } = params;
  const colCount = colWidths.length;
  const columns: LayoutUnit[][] = Array.from({ length: colCount }, () => []);
  for (const unit of cluster) {
    const col = unitColumns.get(unit.id) ?? 0;
    columns[col].push(unit);
  }
  for (const col of columns) {
    col.sort(compareUnitsChronologically);
  }
  orderColumnsByBarycenter(columns, edges, runToUnitId);

  const colHeights = columns.map((col) => {
    if (col.length === 0) return 0;
    const total = col.reduce((acc, unit) => acc + unit.height, 0);
    return total + (col.length - 1) * ROW_GAP;
  });
  const bandHeight = colHeights.reduce((a, b) => Math.max(a, b), 0);

  const placed: PlacedUnit[] = [];
  columns.forEach((col, colIdx) => {
    if (col.length === 0) return;
    let cursorY = bandTopY + Math.max(0, (bandHeight - colHeights[colIdx]) / 2);
    for (const unit of col) {
      placed.push({
        unit,
        x: colOffsets[colIdx] + Math.round((colWidths[colIdx] - unit.width) / 2),
        y: Math.round(cursorY),
      });
      cursorY += unit.height + ROW_GAP;
    }
  });
  return { placed, bandHeight };
};

export const placeLayeredUnits = (
  units: LayoutUnit[],
  edges: RunEdge[],
  runToUnitId: Map<string, string>
): PlacedUnit[] => {
  if (units.length === 0) return [];
  const unitColumns = assignUnitColumns(units, edges, runToUnitId);
  const { colWidths, colOffsets } = computeGlobalColumnGeometry(
    units,
    unitColumns
  );
  const components = partitionComponents(units, edges, runToUnitId);

  const placed: PlacedUnit[] = [];
  let cursorY = CANVAS_PAD_Y;
  components.forEach((cluster, idx) => {
    const result = placeComponentBand({
      cluster,
      unitColumns,
      colWidths,
      colOffsets,
      bandTopY: cursorY,
      edges,
      runToUnitId,
    });
    placed.push(...result.placed);
    const nextCluster = components[idx + 1];
    if (nextCluster) {
      const gap =
        cluster.length === 1 && nextCluster.length === 1
          ? ROW_GAP
          : COMPONENT_GAP;
      cursorY += result.bandHeight + gap;
    }
  });

  return placed;
};
