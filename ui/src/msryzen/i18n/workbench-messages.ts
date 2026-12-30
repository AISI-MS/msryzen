"use client";

import { useCallback } from "react";
import { type Locale, useLocale } from "@/msryzen/i18n";

const ZH_WORKBENCH_MESSAGES = {
  "dock.tab.preview": "文件预览",
  "dock.stripAria": "工作台视图切换",
  "dock.backToFiles": "返回文件列表",
  "dock.closePreview": "关闭预览",
  "dock.selectFilePrompt": "选择工作区文件即可在此预览",
  "files.toolbarHint": "工作区目录",
  "preview.searchPlaceholder": "搜索表格内容…",
  "preview.clearSearch": "清除搜索",
  "preview.filteredRowsCount": "匹配 {matched} / {total} 行 · {cols} 列",
  "preview.noMatches": "没有匹配的行",
  "preview.sortBy": "按 {column} 排序",
  "preview.lineNumbers": "切换行号",
  "preview.wordWrap": "切换自动换行",
  "preview.linesCount": "{count} 行",
  "preview.zoomIn": "放大",
  "preview.zoomOut": "缩小",
  "preview.zoomFit": "适应窗口",
  "preview.zoomActual": "原始大小 (100%)",
  "preview.fullscreen": "全屏预览",
  "preview.exitFullscreen": "退出全屏",
  "preview.error.notFound": "文件不存在或已被移动",
  "preview.error.outsideWorkspace":
    "该文件位于当前工作区及已挂载只读目录之外，不支持直接预览",
  "artifact.htmlReportType": "交互式 HTML 报告",
  "artifact.openReport": "预览报告",
  "webPreview.openInWorkbench": "工作台预览",
  "webPreview.chipPreview": "预览",
  "webPreview.openExternal": "新标签",
  "webPreview.refresh": "刷新页面",
  "webPreview.copyUrl": "复制链接",
  "webPreview.copiedUrl": "已复制链接",
  "webPreview.embedHint": "若目标页面拒绝嵌入，可点右上角在新标签页打开",
} as const;

export type WorkbenchMessageKey = keyof typeof ZH_WORKBENCH_MESSAGES;

const EN_WORKBENCH_MESSAGES: Record<WorkbenchMessageKey, string> = {
  "dock.tab.preview": "Preview",
  "dock.stripAria": "Workbench views",
  "dock.backToFiles": "Back to files",
  "dock.closePreview": "Close preview",
  "dock.selectFilePrompt": "Select a workspace file to preview",
  "files.toolbarHint": "Workspace directory",
  "preview.searchPlaceholder": "Search table...",
  "preview.clearSearch": "Clear search",
  "preview.filteredRowsCount": "{matched} of {total} rows · {cols} cols",
  "preview.noMatches": "No matching rows",
  "preview.sortBy": "Sort by {column}",
  "preview.lineNumbers": "Toggle line numbers",
  "preview.wordWrap": "Toggle word wrap",
  "preview.linesCount": "{count} lines",
  "preview.zoomIn": "Zoom in",
  "preview.zoomOut": "Zoom out",
  "preview.zoomFit": "Fit to pane",
  "preview.zoomActual": "Actual size (100%)",
  "preview.fullscreen": "Fullscreen preview",
  "preview.exitFullscreen": "Exit fullscreen",
  "preview.error.notFound": "File not found or has been moved",
  "preview.error.outsideWorkspace":
    "This file is outside the current workspace and mounted read-only directories and cannot be previewed directly",
  "artifact.htmlReportType": "Interactive HTML report",
  "artifact.openReport": "Open preview",
  "webPreview.openInWorkbench": "Preview",
  "webPreview.chipPreview": "Preview",
  "webPreview.openExternal": "New tab",
  "webPreview.refresh": "Reload page",
  "webPreview.copyUrl": "Copy URL",
  "webPreview.copiedUrl": "URL copied",
  "webPreview.embedHint": "If this site blocks embedding, open it in a new tab",
};

const WORKBENCH_DICTIONARIES: Record<
  Locale,
  Record<WorkbenchMessageKey, string>
> = {
  zh: ZH_WORKBENCH_MESSAGES,
  en: EN_WORKBENCH_MESSAGES,
};

export const translateWorkbench = (
  key: WorkbenchMessageKey,
  locale: Locale,
  params?: Record<string, string | number>
): string => {
  const template = WORKBENCH_DICTIONARIES[locale][key];
  if (!params) return template;
  return template.replace(/\{(\w+)\}/g, (_, name: string) => {
    const value = params[name];
    return value === undefined ? `{${name}}` : String(value);
  });
};

export type WorkbenchTranslator = (
  key: WorkbenchMessageKey,
  params?: Record<string, string | number>
) => string;

export function useWorkbenchMessages() {
  const { locale } = useLocale();
  const tw = useCallback<WorkbenchTranslator>(
    (key, params) => translateWorkbench(key, locale, params),
    [locale]
  );
  return { locale, tw };
}
