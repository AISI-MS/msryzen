"use client";

import { useCallback } from "react";
import { type Locale, useLocale } from "@/msryzen/i18n";

const ZH_TOOL_MESSAGES = {
  "status.running": "运行中",
  "status.completed": "已完成",
  "status.error": "失败",
  "status.interrupted": "待审批",
  "status.stopped": "已停止",
  "status.elapsed": "已运行 {duration}",
  "row.goToApproval": "前往审批",
  "row.expand": "展开详情",
  "row.collapse": "收起详情",
  "row.params": "参数",
  "row.noParams": "无参数",
  "row.output": "输出",
  "row.noOutput": "无输出",
  "row.showMoreLines": "展开其余 {count} 行",
  "row.showLessLines": "收起输出",
  "row.viewRunLog": "查看运行日志",
  "row.viewRunLogShort": "日志",
  "row.locateLineage": "在血缘中定位",
  "row.locateLineageShort": "血缘",
  "activity.category": "{label} {count}",
  "activity.more": "等 {count} 类",
  "activity.stepsRanTools": "已执行 {total} 步 · 运行 {tools}",
  "activity.expand": "展开执行过程",
  "activity.collapse": "收起执行过程",
  "turnProcess.summary": "执行过程 · {phases} 个阶段 · {steps} 步",
  "turnProcess.summaryWithTools": "执行过程 · {phases} 个阶段 · {steps} 步（运行 {tools}）",
  "turnProcess.expand": "展开完整执行过程",
  "turnProcess.collapse": "收起执行过程",
  "subAgent.defaultLabel": "专项助手",
  "subAgent.running": "运行中",
  "subAgent.completed": "已完成",
  "subAgent.error": "失败",
  "subAgent.stopped": "已停止",
  "wake.completed": "后台任务完成",
  "wake.error": "后台任务失败",
  "wake.partialError": "后台任务部分失败",
  "wake.cancelled": "后台任务已取消",
  "wake.default": "后台任务更新",
  "wake.batchCompleted": "批处理任务完成",
  "wake.batchError": "批处理任务失败",
  "wake.batchCount": "{completed}/{total} 完成",
  "wake.viewLineage": "查看血缘",
  "hitl.titleSingle": "需要审批",
  "hitl.titleMulti": "需要审批（共 {count} 项操作）",
  "hitl.composerLockedPlaceholder": "请先处理上方的工具审批请求…",
  "hitl.dangerCommandBadge": "高风险命令",
  "hitl.dangerCommandHint":
    "该操作包含删除文件、修改权限或联网执行脚本等高风险步骤，请核对后再批准。",
  "hitl.pluginRiskTitle": "添加自定义分析工具",
  "hitl.pluginRiskDesc":
    "批准后会保存该工具配置，后续所有对话均可直接调用。",
  "hitl.pluginId": "工具名称",
  "hitl.toolId": "命令标识",
  "hitl.toolLocation": "可执行路径",
  "hitl.runToolName": "分析工具",
  "hitl.runToolInputs": "输入文件",
  "hitl.runToolArgs": "关键参数",
  "hitl.runToolMode": "执行方式",
  "hitl.runToolModeBg": "后台运行",
  "hitl.runToolModeFg": "前台运行",
  "hitl.showRawJson": "查看原始参数",
  "hitl.hideRawJson": "收起原始参数",
  "hitl.approveAll": "全部批准",
  "hitl.rejectAll": "全部拒绝",
  "hitl.submitDecisions": "提交 {count} 项决定",
  "hitl.decisionApprove": "批准",
  "hitl.decisionEdit": "编辑",
  "hitl.decisionReject": "拒绝",
  "hitl.itemIndex": "操作 {index}",
  "hitl.rejectReasonOptional": "拒绝原因（可选）",
  "hitl.rejectReasonPlaceholder": "说明拒绝此操作的原因…",
  "hitl.argError.number": "请输入有效数字",
  "hitl.argError.boolean": "请输入 true 或 false",
  "hitl.argError.json": "请输入合法的 JSON",
  "hitl.streamErrorPrefix": "请求出错",
  "tail.thinking": "正在思考…",
  "tail.generating": "正在生成回复…",
  "tail.stopping": "正在停止…",
  "tail.errorTitle": "本次响应中断",
  "tail.retry": "继续重试",
  "tail.unfinished": "上次运行未生成最终回复，可继续对话或点击继续生成",
  "tail.resume": "继续生成",
} as const;

export type ToolMessageKey = keyof typeof ZH_TOOL_MESSAGES;

const EN_TOOL_MESSAGES: Record<ToolMessageKey, string> = {
  "status.running": "Running",
  "status.completed": "Completed",
  "status.error": "Failed",
  "status.interrupted": "Needs approval",
  "status.stopped": "Stopped",
  "status.elapsed": "{duration}",
  "row.goToApproval": "Go to approval",
  "row.expand": "Expand details",
  "row.collapse": "Collapse details",
  "row.params": "Parameters",
  "row.noParams": "No parameters",
  "row.output": "Output",
  "row.noOutput": "No output",
  "row.showMoreLines": "Show {count} more lines",
  "row.showLessLines": "Collapse output",
  "row.viewRunLog": "View run log",
  "row.viewRunLogShort": "Log",
  "row.locateLineage": "Locate in lineage",
  "row.locateLineageShort": "Lineage",
  "activity.category": "{label} {count}",
  "activity.more": "+{count} more",
  "activity.stepsRanTools": "{total} steps · ran {tools}",
  "activity.expand": "Expand activity",
  "activity.collapse": "Collapse activity",
  "turnProcess.summary": "Execution trace · {phases} phases · {steps} steps",
  "turnProcess.summaryWithTools": "Execution trace · {phases} phases · {steps} steps (ran {tools})",
  "turnProcess.expand": "Expand execution trace",
  "turnProcess.collapse": "Collapse execution trace",
  "subAgent.defaultLabel": "Specialist",
  "subAgent.running": "Running",
  "subAgent.completed": "Completed",
  "subAgent.error": "Failed",
  "subAgent.stopped": "Stopped",
  "wake.completed": "Background run completed",
  "wake.error": "Background run failed",
  "wake.partialError": "Background run partially failed",
  "wake.cancelled": "Background run cancelled",
  "wake.default": "Background run update",
  "wake.batchCompleted": "Background batch completed",
  "wake.batchError": "Background batch failed",
  "wake.batchCount": "{completed}/{total} done",
  "wake.viewLineage": "View lineage",
  "hitl.titleSingle": "Approval required",
  "hitl.titleMulti": "Approval required ({count} actions)",
  "hitl.composerLockedPlaceholder":
    "Resolve the pending approval above first…",
  "hitl.dangerCommandBadge": "High-risk command",
  "hitl.dangerCommandHint":
    "This action deletes files, changes permissions, or runs remote scripts. Review carefully before approving.",
  "hitl.pluginRiskTitle": "Add custom analysis tool",
  "hitl.pluginRiskDesc":
    "Approving saves this tool configuration so it is available across future conversations.",
  "hitl.pluginId": "Tool name",
  "hitl.toolId": "Command ID",
  "hitl.toolLocation": "Executable path",
  "hitl.runToolName": "Analysis tool",
  "hitl.runToolInputs": "Inputs",
  "hitl.runToolArgs": "Key arguments",
  "hitl.runToolMode": "Execution mode",
  "hitl.runToolModeBg": "Background",
  "hitl.runToolModeFg": "Foreground",
  "hitl.showRawJson": "Raw JSON",
  "hitl.hideRawJson": "Hide raw JSON",
  "hitl.approveAll": "Approve all",
  "hitl.rejectAll": "Reject all",
  "hitl.submitDecisions": "Submit {count} decisions",
  "hitl.decisionApprove": "Approve",
  "hitl.decisionEdit": "Edit",
  "hitl.decisionReject": "Reject",
  "hitl.itemIndex": "Action {index}",
  "hitl.rejectReasonOptional": "Rejection reason (optional)",
  "hitl.rejectReasonPlaceholder": "Reason for rejecting this action…",
  "hitl.argError.number": "Enter a valid number",
  "hitl.argError.boolean": "Enter true or false",
  "hitl.argError.json": "Enter valid JSON",
  "hitl.streamErrorPrefix": "Request failed",
  "tail.thinking": "Thinking…",
  "tail.generating": "Generating response…",
  "tail.stopping": "Stopping…",
  "tail.errorTitle": "Response interrupted",
  "tail.retry": "Retry",
  "tail.unfinished": "Previous run ended without a final reply. Send a message or resume.",
  "tail.resume": "Resume",
};

const TOOL_DICTIONARIES: Record<Locale, Record<ToolMessageKey, string>> = {
  zh: ZH_TOOL_MESSAGES,
  en: EN_TOOL_MESSAGES,
};

export const translateToolMessage = (
  key: ToolMessageKey,
  locale: Locale,
  params?: Record<string, string | number>
): string => {
  const template = TOOL_DICTIONARIES[locale][key];
  if (!params) return template;
  return template.replace(/\{(\w+)\}/g, (_, name: string) => {
    const value = params[name];
    return value === undefined ? `{${name}}` : String(value);
  });
};

export type ToolMessageTranslator = (
  key: ToolMessageKey,
  params?: Record<string, string | number>
) => string;

export function useToolMessages() {
  const { locale } = useLocale();
  const tt = useCallback<ToolMessageTranslator>(
    (key, params) => translateToolMessage(key, locale, params),
    [locale]
  );
  return { locale, tt };
}
