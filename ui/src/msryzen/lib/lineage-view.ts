import type { LineageGraph, RunEdge, RunNode, RunStatus } from "@/msryzen/types";
import {
  BATCH_NODE_HEIGHT,
  BATCH_NODE_WIDTH,
  GROUP_PAD_BOTTOM,
  GROUP_PAD_TOP,
  GROUP_PAD_X,
  type LayoutUnit,
  placeLayeredUnits,
  ROW_GAP,
  RUN_NODE_HEIGHT,
  RUN_NODE_WIDTH,
} from "./lineage-layout";

export {
  BATCH_NODE_HEIGHT,
  BATCH_NODE_WIDTH,
  RUN_NODE_HEIGHT,
  RUN_NODE_WIDTH,
} from "./lineage-layout";

export type ToolCategory =
  | "convert"
  | "deconv"
  | "search"
  | "quant"
  | "analysis"
  | "tool"
  | "custom";

export type NormalizedRunStatus =
  | "pending"
  | "running"
  | "completed"
  | "error"
  | "cancelled";

export type LineageStatusFilter = "all" | "running" | "completed" | "error";

export type BatchCounts = {
  running: number;
  completed: number;
  error: number;
  pending: number;
  cancelled: number;
  total: number;
};

export type LineageStatusCounts = {
  all: number;
  running: number;
  completed: number;
  error: number;
};

export type LineageViewRunNode = {
  kind: "run";
  id: string;
  run: RunNode;
  category: ToolCategory;
  normalizedStatus: NormalizedRunStatus;
  parentGroupId: string | null;
  x: number;
  y: number;
  absX: number;
  absY: number;
  width: number;
  height: number;
};

export type LineageViewBatchNode = {
  kind: "batch";
  id: string;
  batchId: string;
  tool: string;
  version: string | null;
  category: ToolCategory;
  members: RunNode[];
  counts: BatchCounts;
  x: number;
  y: number;
  absX: number;
  absY: number;
  width: number;
  height: number;
};

export type LineageViewBatchGroupNode = {
  kind: "batchGroup";
  id: string;
  batchId: string;
  tool: string;
  category: ToolCategory;
  memberIds: string[];
  counts: BatchCounts;
  x: number;
  y: number;
  width: number;
  height: number;
};

export type LineageViewEdge = {
  id: string;
  source: string;
  target: string;
  inputs: string[];
  label: string;
};

export type LineageViewGraph = {
  groups: LineageViewBatchGroupNode[];
  runs: LineageViewRunNode[];
  batches: LineageViewBatchNode[];
  edges: LineageViewEdge[];
  statusCounts: LineageStatusCounts;
  batchIds: string[];
  hasCollapsedBatches: boolean;
  hasExpandedBatches: boolean;
};

export type BuildLineageViewOptions = {
  statusFilter?: LineageStatusFilter;
  collapsedBatches?: ReadonlySet<string>;
  expandedBatches?: ReadonlySet<string>;
};

export type HighlightedLineage = {
  highlightedNodeIds: Set<string>;
  highlightedEdgeIds: Set<string>;
};

export type FocusTarget =
  | { kind: "run"; runId: string; batchId: string | null }
  | { kind: "batch"; batchId: string };

export const BATCH_COLLAPSE_THRESHOLD = 3;

const DECLARED_TOOL_CATEGORIES = new Set<ToolCategory>([
  "convert",
  "deconv",
  "search",
  "quant",
  "analysis",
]);

const CATEGORY_PATTERNS: ReadonlyArray<readonly [RegExp, ToolCategory]> = [
  [/convert|format|export/i, "convert"],
  [/deconv|feature/i, "deconv"],
  [/search|ident/i, "search"],
  [/quant|diff/i, "quant"],
  [/analysis|manifest|report|qc/i, "analysis"],
];

export const TOOL_CATEGORY_DOT_CLASS: Record<ToolCategory, string> = {
  convert: "bg-blue-500 dark:bg-blue-400",
  deconv: "bg-teal-600 dark:bg-teal-400",
  search: "bg-indigo-500 dark:bg-indigo-400",
  quant: "bg-amber-600 dark:bg-amber-400",
  analysis: "bg-emerald-600 dark:bg-emerald-400",
  tool: "bg-slate-500 dark:bg-slate-400",
  custom: "bg-zinc-500 dark:bg-zinc-400",
};

export const batchNodeId = (batchId: string): string => `batch:${batchId}`;

export const batchGroupId = (batchId: string): string =>
  `batch-group:${batchId}`;

export const getToolCategory = (
  tool: string,
  declaredCategory?: string | null,
  toolSource?: "builtin" | "user" | null
): ToolCategory => {
  const declared = declaredCategory?.trim().toLowerCase() as
    | ToolCategory
    | undefined;
  if (declared && DECLARED_TOOL_CATEGORIES.has(declared)) {
    return declared;
  }
  const normalized = tool.trim();
  const matched = CATEGORY_PATTERNS.find(([pattern]) =>
    pattern.test(normalized)
  );
  if (matched) return matched[1];
  return toolSource === "user" ? "custom" : "tool";
};

export const normalizeRunStatus = (
  status: RunStatus | string
): NormalizedRunStatus => {
  const key = String(status).toLowerCase();
  if (key === "running") return "running";
  if (key === "completed" || key === "success") return "completed";
  if (key === "error") return "error";
  if (key === "cancelled") return "cancelled";
  return "pending";
};

export const matchesStatusFilter = (
  status: RunStatus | string,
  filter: LineageStatusFilter
): boolean => {
  if (filter === "all") return true;
  return normalizeRunStatus(status) === filter;
};

export const summarizeBatchCounts = (members: RunNode[]): BatchCounts => {
  const counts: BatchCounts = {
    running: 0,
    completed: 0,
    error: 0,
    pending: 0,
    cancelled: 0,
    total: members.length,
  };
  for (const run of members) {
    counts[normalizeRunStatus(run.status)] += 1;
  }
  return counts;
};

export const isBatchCollapsed = (
  batchId: string,
  memberCount: number,
  options: BuildLineageViewOptions = {}
): boolean => {
  if (memberCount < 2) return false;
  if (options.expandedBatches?.has(batchId)) return false;
  if (options.collapsedBatches?.has(batchId)) return true;
  return memberCount >= BATCH_COLLAPSE_THRESHOLD;
};

export const abbreviateId = (id: string, maxLen = 12): string =>
  id.length <= maxLen ? id : `${id.slice(0, maxLen - 1)}…`;

export const getFirstInputSummary = (
  run: RunNode
): { firstName: string; fullPath: string; extraCount: number } | null => {
  const paths: string[] = [];
  for (const list of Object.values(run.inputs ?? {})) {
    for (const item of list) {
      if (item.path) paths.push(item.path);
    }
  }
  if (paths.length === 0) return null;
  const fullPath = paths[0];
  const cleaned = fullPath.replace(/\/+$/, "");
  const firstName = cleaned.split(/[\\/]/).filter(Boolean).pop() ?? fullPath;
  return { firstName, fullPath, extraCount: paths.length - 1 };
};

export const getErrorFirstLine = (
  message: string | null | undefined
): string | null => {
  if (!message) return null;
  const line = message
    .split(/\r?\n/)
    .map((part) => part.trim())
    .find((part) => part.length > 0);
  return line ?? null;
};

export const resolveFocusTarget = (
  data: LineageGraph | undefined,
  focusId: string | null | undefined
): FocusTarget | null => {
  if (!data || !focusId) return null;
  const direct = data.nodes.find((node) => node.run_id === focusId);
  if (direct) {
    return {
      kind: "run",
      runId: direct.run_id,
      batchId: direct.batch_id ?? null,
    };
  }
  if (data.nodes.some((node) => node.batch_id === focusId)) {
    return { kind: "batch", batchId: focusId };
  }
  return null;
};

export const computeHighlightedLineage = (
  targetId: string | null,
  edges: ReadonlyArray<{ id: string; source: string; target: string }>
): HighlightedLineage => {
  const highlightedNodeIds = new Set<string>();
  const highlightedEdgeIds = new Set<string>();
  if (!targetId) return { highlightedNodeIds, highlightedEdgeIds };
  highlightedNodeIds.add(targetId);

  const incoming = new Map<string, Array<{ id: string; next: string }>>();
  const outgoing = new Map<string, Array<{ id: string; next: string }>>();
  for (const edge of edges) {
    const inList = incoming.get(edge.target) ?? [];
    inList.push({ id: edge.id, next: edge.source });
    incoming.set(edge.target, inList);
    const outList = outgoing.get(edge.source) ?? [];
    outList.push({ id: edge.id, next: edge.target });
    outgoing.set(edge.source, outList);
  }

  const walk = (adj: Map<string, Array<{ id: string; next: string }>>) => {
    const visited = new Set<string>([targetId]);
    const queue = [targetId];
    while (queue.length > 0) {
      const current = queue.shift()!;
      for (const link of adj.get(current) ?? []) {
        highlightedEdgeIds.add(link.id);
        highlightedNodeIds.add(link.next);
        if (!visited.has(link.next)) {
          visited.add(link.next);
          queue.push(link.next);
        }
      }
    }
  };

  walk(incoming);
  walk(outgoing);
  return { highlightedNodeIds, highlightedEdgeIds };
};

const computeStatusCounts = (nodes: RunNode[]): LineageStatusCounts => {
  const counts: LineageStatusCounts = {
    all: nodes.length,
    running: 0,
    completed: 0,
    error: 0,
  };
  for (const node of nodes) {
    const normalized = normalizeRunStatus(node.status);
    if (normalized === "running") counts.running += 1;
    else if (normalized === "completed") counts.completed += 1;
    else if (normalized === "error") counts.error += 1;
  }
  return counts;
};

const groupRunsByBatch = (nodes: RunNode[]): Map<string, RunNode[]> => {
  const groups = new Map<string, RunNode[]>();
  for (const node of nodes) {
    if (!node.batch_id) continue;
    const list = groups.get(node.batch_id) ?? [];
    list.push(node);
    groups.set(node.batch_id, list);
  }
  for (const members of groups.values()) {
    members.sort(
      (a, b) =>
        (a.started_at ?? "").localeCompare(b.started_at ?? "") ||
        a.run_id.localeCompare(b.run_id)
    );
  }
  return groups;
};

const createLayoutUnits = (
  nodes: RunNode[],
  batchGroups: Map<string, RunNode[]>,
  options: BuildLineageViewOptions
) => {
  const units: LayoutUnit[] = [];
  const runToViewId = new Map<string, string>();
  const runToUnitId = new Map<string, string>();
  const emittedBatches = new Set<string>();
  let hasCollapsedBatches = false;
  let hasExpandedBatches = false;

  for (const node of nodes) {
    const bid = node.batch_id;
    const members = bid ? batchGroups.get(bid) : undefined;
    if (!bid || !members || members.length < 2) {
      units.push({
        kind: "run",
        id: node.run_id,
        run: node,
        width: RUN_NODE_WIDTH,
        height: RUN_NODE_HEIGHT,
      });
      runToViewId.set(node.run_id, node.run_id);
      runToUnitId.set(node.run_id, node.run_id);
      continue;
    }
    if (emittedBatches.has(bid)) continue;
    emittedBatches.add(bid);

    if (isBatchCollapsed(bid, members.length, options)) {
      hasCollapsedBatches = true;
      const id = batchNodeId(bid);
      units.push({
        kind: "batch",
        id,
        batchId: bid,
        members,
        width: BATCH_NODE_WIDTH,
        height: BATCH_NODE_HEIGHT,
      });
      for (const member of members) {
        runToViewId.set(member.run_id, id);
        runToUnitId.set(member.run_id, id);
      }
      continue;
    }

    hasExpandedBatches = true;
    const groupId = batchGroupId(bid);
    const height =
      GROUP_PAD_TOP +
      members.length * RUN_NODE_HEIGHT +
      (members.length - 1) * ROW_GAP +
      GROUP_PAD_BOTTOM;
    units.push({
      kind: "batchGroup",
      id: groupId,
      batchId: bid,
      members,
      width: RUN_NODE_WIDTH + GROUP_PAD_X * 2,
      height,
    });
    for (const member of members) {
      runToViewId.set(member.run_id, member.run_id);
      runToUnitId.set(member.run_id, groupId);
    }
  }

  return {
    units,
    runToViewId,
    runToUnitId,
    hasCollapsedBatches,
    hasExpandedBatches,
  };
};

const rewriteEdges = (
  edges: RunEdge[],
  runToViewId: Map<string, string>
): LineageViewEdge[] => {
  const byPair = new Map<
    string,
    { source: string; target: string; inputs: Set<string> }
  >();
  for (const edge of edges) {
    const source = runToViewId.get(edge.source);
    const target = runToViewId.get(edge.target);
    if (!source || !target || source === target) continue;
    const key = `${source}->${target}`;
    const existing = byPair.get(key) ?? {
      source,
      target,
      inputs: new Set<string>(),
    };
    if (edge.input) existing.inputs.add(edge.input);
    byPair.set(key, existing);
  }
  return Array.from(byPair.entries()).map(([key, entry]) => {
    const inputs = Array.from(entry.inputs);
    return {
      id: `edge:${key}`,
      source: entry.source,
      target: entry.target,
      inputs,
      label: inputs.join(", "),
    };
  });
};

const categoryForRun = (run: RunNode): ToolCategory =>
  getToolCategory(run.tool, run.category, run.tool_source);

const materializePlacedUnits = (
  placed: ReturnType<typeof placeLayeredUnits>
) => {
  const groups: LineageViewBatchGroupNode[] = [];
  const runs: LineageViewRunNode[] = [];
  const batches: LineageViewBatchNode[] = [];

  for (const { unit, x, y } of placed) {
    if (unit.kind === "run") {
      runs.push({
        kind: "run",
        id: unit.id,
        run: unit.run,
        category: categoryForRun(unit.run),
        normalizedStatus: normalizeRunStatus(unit.run.status),
        parentGroupId: null,
        x,
        y,
        absX: x,
        absY: y,
        width: unit.width,
        height: unit.height,
      });
    } else if (unit.kind === "batch") {
      const first = unit.members[0];
      batches.push({
        kind: "batch",
        id: unit.id,
        batchId: unit.batchId,
        tool: first.tool,
        version: first.version ?? null,
        category: categoryForRun(first),
        members: unit.members,
        counts: summarizeBatchCounts(unit.members),
        x,
        y,
        absX: x,
        absY: y,
        width: unit.width,
        height: unit.height,
      });
    } else {
      const first = unit.members[0];
      groups.push({
        kind: "batchGroup",
        id: unit.id,
        batchId: unit.batchId,
        tool: first.tool,
        category: categoryForRun(first),
        memberIds: unit.members.map((member) => member.run_id),
        counts: summarizeBatchCounts(unit.members),
        x,
        y,
        width: unit.width,
        height: unit.height,
      });
      unit.members.forEach((member, idx) => {
        const relX = GROUP_PAD_X;
        const relY = GROUP_PAD_TOP + idx * (RUN_NODE_HEIGHT + ROW_GAP);
        runs.push({
          kind: "run",
          id: member.run_id,
          run: member,
          category: categoryForRun(member),
          normalizedStatus: normalizeRunStatus(member.status),
          parentGroupId: unit.id,
          x: relX,
          y: relY,
          absX: x + relX,
          absY: y + relY,
          width: RUN_NODE_WIDTH,
          height: RUN_NODE_HEIGHT,
        });
      });
    }
  }

  return { groups, runs, batches };
};

export const buildLineageViewGraph = (
  data: LineageGraph | undefined,
  options: BuildLineageViewOptions = {}
): LineageViewGraph => {
  const allNodes = data?.nodes ?? [];
  const allEdges = data?.edges ?? [];
  const statusCounts = computeStatusCounts(allNodes);
  const statusFilter = options.statusFilter ?? "all";

  const filteredNodes = allNodes.filter((node) =>
    matchesStatusFilter(node.status, statusFilter)
  );
  const visibleRunIds = new Set(filteredNodes.map((node) => node.run_id));
  const filteredEdges = allEdges.filter(
    (edge) => visibleRunIds.has(edge.source) && visibleRunIds.has(edge.target)
  );

  const batchGroups = groupRunsByBatch(filteredNodes);
  const batchIds = Array.from(batchGroups.entries())
    .filter(([, members]) => members.length >= 2)
    .map(([batchId]) => batchId);

  const {
    units,
    runToViewId,
    runToUnitId,
    hasCollapsedBatches,
    hasExpandedBatches,
  } = createLayoutUnits(filteredNodes, batchGroups, options);

  const placed = placeLayeredUnits(units, filteredEdges, runToUnitId);
  const { groups, runs, batches } = materializePlacedUnits(placed);
  const edges = rewriteEdges(filteredEdges, runToViewId);

  return {
    groups,
    runs,
    batches,
    edges,
    statusCounts,
    batchIds,
    hasCollapsedBatches,
    hasExpandedBatches,
  };
};
