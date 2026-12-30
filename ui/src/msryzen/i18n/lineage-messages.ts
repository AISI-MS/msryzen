"use client";

import { useCallback } from "react";
import { type Locale, useLocale } from "@/msryzen/i18n";

const ZH_LINEAGE_MESSAGES = {
  "category.convert": "格式转换",
  "category.deconv": "特征与去卷积",
  "category.search": "谱库与搜库",
  "category.quant": "定量与差异",
  "category.analysis": "样本与分析",
  "category.tool": "分析工具",
  "category.custom": "自定义工具",
  "filter.all": "全部",
  "filter.running": "运行中",
  "filter.completed": "已完成",
  "filter.error": "失败",
  "filter.keyPath": "仅关键路径",
  "filter.keyPathHint": "折叠普通探索轮次，仅保留基准、最优与留出关键依赖链",
  "toolbar.zoomIn": "放大",
  "toolbar.zoomOut": "缩小",
  "toolbar.zoomReset": "重置缩放为 100%",
  "toolbar.fitView": "适应画布",
  "toolbar.resetLayout": "重置布局",
  "toolbar.expandAllBatches": "展开全部批次",
  "toolbar.collapseAllBatches": "收起全部批次",
  "toolbar.noMatch": "当前筛选条件下暂无匹配运行。",
  "canvas.expand": "展开画布",
  "canvas.collapse": "退出全屏",
  "canvas.expandHint": "全屏展开画布",
  "canvas.collapseHint": "退出全屏 (Esc)",
  "node.backgroundBadge": "后台",
  "node.outputCount": "{count} 产物",
  "node.outputCountSingle": "1 产物",
  "node.upstreamInput": "上游输入",
  "batch.label": "批处理",
  "batch.expand": "展开 ({count})",
  "batch.collapse": "收起",
  "batch.summaryCompleted": "成功 {count}",
  "batch.summaryRunning": "运行中 {count}",
  "batch.summaryError": "失败 {count}",
  "batch.summaryPending": "等待 {count}",
  "batch.summaryTotal": "共 {count}",
  "batch.groupTitle": "批次 {id}",
  "edge.parentRun": "上一步",
  "details.copyRunId": "复制运行 ID",
  "details.copiedRunId": "已复制运行 ID",
  "details.copyJson": "复制 JSON",
  "details.copiedJson": "已复制参数 JSON",
  "details.noParams": "无参数",
  "details.noInputs": "无输入文件",
  "details.noOutputs": "无输出产物",
  "details.errorTitle": "错误详情",
  "details.showMore": "展开",
  "details.showLess": "收起",
  "details.paramKey": "参数名",
  "details.paramValue": "值",
  "details.batchId": "批次",
  "details.outputKind.html": "HTML",
  "details.outputKind.table": "表格",
  "details.outputKind.dir": "目录",
  "details.outputKind.file": "文件",
  "details.viewLog": "查看日志",
  "details.close": "关闭详情",
  "details.maximize": "最大化详情",
  "details.restore": "还原大小",
  "details.resizeHandle": "拖拽调整详情高度",
  "locate.button": "血缘定位",
  "locate.aria": "在运行血缘中定位",
} as const;

export type LineageMessageKey = keyof typeof ZH_LINEAGE_MESSAGES;

const EN_LINEAGE_MESSAGES: Record<LineageMessageKey, string> = {
  "category.convert": "Convert",
  "category.deconv": "Deconv",
  "category.search": "Search",
  "category.quant": "Quant",
  "category.analysis": "Analysis",
  "category.tool": "Analysis tool",
  "category.custom": "Custom tool",
  "filter.all": "All",
  "filter.running": "Running",
  "filter.completed": "Completed",
  "filter.error": "Failed",
  "filter.keyPath": "Key path",
  "filter.keyPathHint": "Collapse intermediate exploration trials to show baseline, winners, and holdout lineage",
  "toolbar.zoomIn": "Zoom in",
  "toolbar.zoomOut": "Zoom out",
  "toolbar.zoomReset": "Reset zoom to 100%",
  "toolbar.fitView": "Fit view",
  "toolbar.resetLayout": "Reset layout",
  "toolbar.expandAllBatches": "Expand all batches",
  "toolbar.collapseAllBatches": "Collapse all batches",
  "toolbar.noMatch": "No runs match the current filter.",
  "canvas.expand": "Expand",
  "canvas.collapse": "Exit fullscreen",
  "canvas.expandHint": "Expand canvas to fullscreen",
  "canvas.collapseHint": "Exit fullscreen (Esc)",
  "node.backgroundBadge": "BG",
  "node.outputCount": "{count} outputs",
  "node.outputCountSingle": "1 output",
  "node.upstreamInput": "Upstream",
  "batch.label": "Batch",
  "batch.expand": "Expand ({count})",
  "batch.collapse": "Collapse",
  "batch.summaryCompleted": "{count} ok",
  "batch.summaryRunning": "{count} running",
  "batch.summaryError": "{count} failed",
  "batch.summaryPending": "{count} pending",
  "batch.summaryTotal": "{count} total",
  "batch.groupTitle": "Batch {id}",
  "edge.parentRun": "previous step",
  "details.copyRunId": "Copy run ID",
  "details.copiedRunId": "Run ID copied",
  "details.copyJson": "Copy JSON",
  "details.copiedJson": "Parameters JSON copied",
  "details.noParams": "No parameters",
  "details.noInputs": "No inputs",
  "details.noOutputs": "No outputs",
  "details.errorTitle": "Error details",
  "details.showMore": "Expand",
  "details.showLess": "Collapse",
  "details.paramKey": "Parameter",
  "details.paramValue": "Value",
  "details.batchId": "Batch",
  "details.outputKind.html": "HTML",
  "details.outputKind.table": "Table",
  "details.outputKind.dir": "Dir",
  "details.outputKind.file": "File",
  "details.viewLog": "View log",
  "details.close": "Close details",
  "details.maximize": "Maximize details",
  "details.restore": "Restore size",
  "details.resizeHandle": "Drag to resize details height",
  "locate.button": "Locate",
  "locate.aria": "Locate in lineage",
};

const LINEAGE_DICTIONARIES: Record<Locale, Record<LineageMessageKey, string>> =
  {
    zh: ZH_LINEAGE_MESSAGES,
    en: EN_LINEAGE_MESSAGES,
  };

export const translateLineage = (
  key: LineageMessageKey,
  locale: Locale,
  params?: Record<string, string | number>
): string => {
  const template = LINEAGE_DICTIONARIES[locale][key];
  if (!params) return template;
  return template.replace(/\{(\w+)\}/g, (_, name: string) => {
    const value = params[name];
    return value === undefined ? `{${name}}` : String(value);
  });
};

export type LineageTranslator = (
  key: LineageMessageKey,
  params?: Record<string, string | number>
) => string;

export function useLineageMessages() {
  const { locale } = useLocale();
  const tl = useCallback<LineageTranslator>(
    (key, params) => translateLineage(key, locale, params),
    [locale]
  );
  return { locale, tl };
}
