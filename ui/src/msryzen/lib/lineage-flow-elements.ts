import type {
  LineageBatchFlowNode,
  LineageBatchGroupFlowNode,
} from "@/msryzen/components/LineageBatchNode";
import type { LineageFlowEdge } from "@/msryzen/components/LineageEdge";
import type { LineageRunFlowNode } from "@/msryzen/components/LineageRunNode";
import {
  BATCH_NODE_HEIGHT,
  BATCH_NODE_WIDTH,
  RUN_NODE_HEIGHT,
  RUN_NODE_WIDTH,
} from "@/msryzen/lib/lineage-layout";
import type { LineageViewGraph } from "@/msryzen/lib/lineage-view";

export type LineageFlowNode =
  | LineageRunFlowNode
  | LineageBatchFlowNode
  | LineageBatchGroupFlowNode;

export const miniMapNodeColor = (node: LineageFlowNode): string => {
  if (node.type === "batchGroup") return "hsl(var(--surface-2-hsl))";
  if (node.type === "batch") {
    if (node.data.counts.error > 0) return "hsl(var(--danger-hsl))";
    if (node.data.counts.running > 0) return "hsl(var(--primary))";
    return "hsl(var(--success-hsl))";
  }
  const status = node.data.normalizedStatus;
  if (status === "running") return "hsl(var(--primary))";
  if (status === "completed") return "hsl(var(--success-hsl))";
  if (status === "error") return "hsl(var(--danger-hsl))";
  if (status === "pending") return "hsl(var(--warning-hsl))";
  return "hsl(var(--muted-foreground))";
};

export type FlowProjectionInput = {
  viewGraph: LineageViewGraph;
  onExpandBatch: (batchId: string) => void;
  onCollapseBatch: (batchId: string) => void;
};

export const toReactFlowElements = (input: FlowProjectionInput) => {
  const { viewGraph, onExpandBatch, onCollapseBatch } = input;
  const nodes: LineageFlowNode[] = [];

  for (const group of viewGraph.groups) {
    nodes.push({
      id: group.id,
      type: "batchGroup",
      position: { x: group.x, y: group.y },
      width: group.width,
      height: group.height,
      measured: { width: group.width, height: group.height },
      style: { width: group.width, height: group.height },
      selectable: false,
      draggable: false,
      zIndex: -1,
      data: {
        batchId: group.batchId,
        tool: group.tool,
        category: group.category,
        counts: group.counts,
        width: group.width,
        height: group.height,
        memberIds: group.memberIds,
        onCollapse: onCollapseBatch,
      },
    });
  }

  for (const runNode of viewGraph.runs) {
    nodes.push({
      id: runNode.id,
      type: "run",
      parentId: runNode.parentGroupId ?? undefined,
      extent: runNode.parentGroupId ? "parent" : undefined,
      position: { x: runNode.x, y: runNode.y },
      width: RUN_NODE_WIDTH,
      height: RUN_NODE_HEIGHT,
      measured: { width: RUN_NODE_WIDTH, height: RUN_NODE_HEIGHT },
      draggable: false,
      zIndex: 10,
      data: {
        run: runNode.run,
        category: runNode.category,
        normalizedStatus: runNode.normalizedStatus,
      },
    });
  }

  for (const batch of viewGraph.batches) {
    nodes.push({
      id: batch.id,
      type: "batch",
      position: { x: batch.x, y: batch.y },
      width: BATCH_NODE_WIDTH,
      height: BATCH_NODE_HEIGHT,
      measured: { width: BATCH_NODE_WIDTH, height: BATCH_NODE_HEIGHT },
      draggable: false,
      zIndex: 10,
      data: {
        batchId: batch.batchId,
        tool: batch.tool,
        version: batch.version,
        category: batch.category,
        counts: batch.counts,
        onExpand: onExpandBatch,
      },
    });
  }

  const edges: LineageFlowEdge[] = viewGraph.edges.map((edge) => ({
    id: edge.id,
    source: edge.source,
    target: edge.target,
    type: "lineage",
    zIndex: 1,
    data: {
      inputs: edge.inputs,
      label: edge.label,
    },
  }));

  return { nodes, edges };
};
