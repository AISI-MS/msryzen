"use client";

import { useCallback } from "react";
import { type Locale, useLocale } from "@/msryzen/i18n";

const ZH_EXTENSIONS_MESSAGES = {
  "page.title": "扩展",
  "page.loading": "正在加载扩展配置…",
  "page.loadFailed": "加载扩展失败：{error}",
  "page.missingBackend": "未配置后端服务地址，无法完成操作。",

  "mcp.groupTitle": "MCP 服务器",
  "mcp.groupHint": "接入外部 HTTP 或本地 stdio MCP 服务，自动为对话扩展工具能力。",
  "mcp.summary": "{total} 个服务 · {connected} 个已连接 · {tools} 个工具",
  "mcp.refresh": "刷新",
  "mcp.refreshing": "刷新中…",
  "mcp.refreshed": "MCP 服务状态已刷新",
  "mcp.addButton": "添加 MCP 服务器",
  "mcp.empty": "尚未配置 MCP 服务器。点击右上角「添加 MCP 服务器」开始接入。",
  "mcp.transport.http": "HTTP",
  "mcp.transport.stdio": "stdio",
  "mcp.status.connected": "已连接 · {count} 个工具",
  "mcp.status.error": "连接失败",
  "mcp.status.disabled": "已停用",
  "mcp.toggleAria": "启用或停用 {name}",
  "mcp.test": "测试",
  "mcp.testing": "测试中…",
  "mcp.testOk": "连接成功：{count} 个工具（{latency} ms）",
  "mcp.testFailed": "连接失败：{error}",
  "mcp.toolsButton": "工具 ({count})",
  "mcp.toolsEmpty": "该服务未暴露任何工具。",
  "mcp.toolReadOnly": "只读",
  "mcp.toolWrite": "写入",
  "mcp.toolDestructive": "破坏性",
  "mcp.errorToggleHide": "收起错误详情",
  "mcp.edit": "编辑",
  "mcp.delete": "删除",
  "mcp.deleteTitle": "删除 MCP 服务器",
  "mcp.deleteMessage":
    "确认删除 MCP 服务器「{name}」？删除后将立即断开连接并移除其工具。",
  "mcp.deleteConfirm": "确认删除",
  "mcp.deleting": "删除中…",
  "mcp.deleted": "已删除 MCP 服务器：{name}",
  "mcp.deleteFailed": "删除 MCP 服务器失败：{error}",
  "mcp.toggledOn": "已启用 MCP 服务器：{name}",
  "mcp.toggledOff": "已停用 MCP 服务器：{name}",
  "mcp.toggleFailed": "切换服务状态失败：{error}",
  "mcp.saved": "已保存 MCP 服务器：{name}",
  "mcp.imported": "已导入 {count} 个 MCP 服务器",
  "mcp.importEntryFailed": "导入服务「{name}」失败：{error}",
  "mcp.importFailedWithSkipped":
    "导入服务「{name}」失败（已跳过其余 {skipped} 个）：{error}",
  "mcp.importPartialNoSkip":
    "已导入 {imported} 个服务，导入「{name}」失败：{error}",
  "mcp.importPartialFailed":
    "已导入 {imported} 个服务，导入「{name}」失败（已跳过其余 {skipped} 个）：{error}",

  "form.addTitle": "添加 MCP 服务器",
  "form.editTitle": "编辑 MCP 服务器",
  "form.modeForm": "表单配置",
  "form.modeJson": "JSON 导入",
  "form.name": "服务名称",
  "form.namePlaceholder": "例如 my-mcp-server",
  "form.nameHint":
    "仅限小写字母、数字、下划线或短横线，以字母或数字开头（1–48 字符，不可包含 __）。",
  "form.transport": "传输协议",
  "form.timeout": "超时时间（秒）",
  "form.timeoutHint": "范围 1–300 秒，默认 15 秒。",
  "form.enabled": "启用此服务",
  "form.url": "服务地址（URL）",
  "form.urlPlaceholder": "http://127.0.0.1:7000/mcp",
  "form.urlHint": "支持 http:// 或 https://，请通过请求头传递认证凭据，勿将密钥写入 URL。",
  "form.headers": "请求头（Headers，可选）",
  "form.command": "启动命令（Command）",
  "form.commandPlaceholder": "例如 python 或 npx",
  "form.args": "命令参数（Args，每行一个）",
  "form.argsPlaceholder": "-m\nmy_mcp_server",
  "form.env": "环境变量（Env，可选）",
  "form.kvKeyPlaceholder": "键名",
  "form.kvValuePlaceholder": "值",
  "form.kvSavedPlaceholder": "已保存（留空保留）",
  "form.kvAdd": "添加一项",
  "form.kvRemove": "移除此项",
  "form.kvEmpty": "暂无自定义项。",
  "form.jsonLabel": "粘贴 mcpServers JSON 配置",
  "form.jsonPlaceholder":
    '{\n  "mcpServers": {\n    "my-server": {\n      "transport": "http",\n      "url": "http://127.0.0.1:7000/mcp"\n    }\n  }\n}',
  "form.jsonHint":
    "支持包含 mcpServers 外层对象或直接以服务名为键的 JSON，可一次导入一个或多个服务。",
  "form.testButton": "测试连接",
  "form.saveButton": "保存",
  "form.importButton": "导入并保存",
  "form.saving": "保存中…",
  "form.cancel": "取消",

  "form.err.invalidName":
    "服务名称不合法，请使用 1–48 位小写字母、数字、下划线或短横线，且不可包含 __。",
  "form.err.duplicateName": "已存在同名 MCP 服务器：{name}",
  "form.err.duplicateImport": "以下 MCP 服务器已存在，导入已取消：{name}",
  "form.err.invalidTimeout": "超时时间必须为 1 到 300 之间的数字。",
  "form.err.invalidUrl": "请填写合法的 http:// 或 https:// 地址（不含内嵌账密）。",
  "form.err.missingCommand": "stdio 模式必须填写启动命令。",
  "form.err.emptyJson": "请先粘贴 JSON 配置内容。",
  "form.err.invalidJson": "JSON 语法无效，请检查括号与引号。",
  "form.err.expectedObject": "配置必须为 JSON 对象。",
  "form.err.noServers": "未在 JSON 中找到任何服务器条目。",
  "form.err.entryName": "服务名称「{name}」不合法。",
  "form.err.entryConfig": "服务「{name}」的配置必须为对象。",
  "form.err.entryTransport": "服务「{name}」的传输类型无效，仅支持 http 或 stdio。",
  "form.err.entryUrl": "服务「{name}」缺少合法的 http(s) URL。",
  "form.err.entryCommand": "服务「{name}」缺少启动命令 command。",
  "form.err.entryArgs": "服务「{name}」的 args 必须为字符串数组。",
  "form.err.entryMap": "服务「{name}」的 headers 或 env 必须为字符串键值对象。",
  "form.err.entryTimeout": "服务「{name}」的 timeout_s 必须为 1–300 的数字。",
  "form.err.entryEnabled": "服务「{name}」的 enabled 必须为布尔值。",

  "skills.groupTitle": "自定义技能（Skills）",
  "skills.groupHint": "将自定义 SKILL.md 放入用户技能目录，刷新后无需重启即可生效。",
  "skills.openFolder": "打开技能目录",
  "skills.copyPath": "复制技能目录路径",
  "skills.pathCopied": "已复制技能目录路径",
  "skills.copyFailed": "复制技能目录路径失败：{error}",
  "skills.openFailed": "打开技能目录失败：{error}",
  "skills.refresh": "刷新",
  "skills.refreshing": "刷新中…",
  "skills.refreshed": "技能清单已刷新",
  "skills.refreshFailed": "刷新技能失败：{error}",
  "skills.section.user": "用户自定义",
  "skills.section.plugin": "工具插件",
  "skills.section.builtin": "内置技能",
  "skills.emptyUser": "暂无用户自定义技能。可在技能目录中新建 <技能名>/SKILL.md 后点击刷新。",
  "skills.emptyGroup": "该分类下暂无技能。",
  "skills.status.ready": "就绪",
  "skills.status.invalid": "无效",
  "skills.readOnlyBadge": "只读",
  "skills.delete": "删除自定义技能",
  "skills.deleteTitle": "删除自定义技能",
  "skills.deleteMessage":
    "确认删除用户自定义技能「{name}」？对应目录将被永久移除，不可撤销。",
  "skills.deleteConfirm": "确认删除",
  "skills.deleting": "删除中…",
  "skills.deleted": "已删除自定义技能：{name}",
  "skills.deleteFailed": "删除自定义技能失败：{error}",
} as const;

export type ExtensionsMessageKey = keyof typeof ZH_EXTENSIONS_MESSAGES;

const EN_EXTENSIONS_MESSAGES: Record<ExtensionsMessageKey, string> = {
  "page.title": "Extensions",
  "page.loading": "Loading extensions…",
  "page.loadFailed": "Failed to load extensions: {error}",
  "page.missingBackend": "Backend service URL is not configured.",

  "mcp.groupTitle": "MCP Servers",
  "mcp.groupHint":
    "Connect external HTTP or local stdio MCP servers to expand available tools in chat.",
  "mcp.summary": "{total} servers · {connected} connected · {tools} tools",
  "mcp.refresh": "Refresh",
  "mcp.refreshing": "Refreshing…",
  "mcp.refreshed": "MCP server statuses refreshed",
  "mcp.addButton": "Add MCP Server",
  "mcp.empty":
    'No MCP servers configured yet. Click "Add MCP Server" to connect one.',
  "mcp.transport.http": "HTTP",
  "mcp.transport.stdio": "stdio",
  "mcp.status.connected": "Connected · {count} tools",
  "mcp.status.error": "Error",
  "mcp.status.disabled": "Disabled",
  "mcp.toggleAria": "Enable or disable {name}",
  "mcp.test": "Test",
  "mcp.testing": "Testing…",
  "mcp.testOk": "Connected: {count} tools ({latency} ms)",
  "mcp.testFailed": "Connection failed: {error}",
  "mcp.toolsButton": "Tools ({count})",
  "mcp.toolsEmpty": "This server did not expose any tools.",
  "mcp.toolReadOnly": "Read-only",
  "mcp.toolWrite": "Write",
  "mcp.toolDestructive": "Destructive",
  "mcp.errorToggleHide": "Hide error details",
  "mcp.edit": "Edit",
  "mcp.delete": "Delete",
  "mcp.deleteTitle": "Delete MCP Server",
  "mcp.deleteMessage":
    'Delete MCP server "{name}"? Its connection will close immediately and its tools will be removed.',
  "mcp.deleteConfirm": "Delete",
  "mcp.deleting": "Deleting…",
  "mcp.deleted": "Deleted MCP server: {name}",
  "mcp.deleteFailed": "Failed to delete MCP server: {error}",
  "mcp.toggledOn": "Enabled MCP server: {name}",
  "mcp.toggledOff": "Disabled MCP server: {name}",
  "mcp.toggleFailed": "Failed to update server state: {error}",
  "mcp.saved": "Saved MCP server: {name}",
  "mcp.imported": "Imported {count} MCP servers",
  "mcp.importEntryFailed": 'Failed to import "{name}": {error}',
  "mcp.importFailedWithSkipped":
    'Failed to import "{name}" ({skipped} remaining skipped): {error}',
  "mcp.importPartialNoSkip":
    'Imported {imported} server(s); failed on "{name}": {error}',
  "mcp.importPartialFailed":
    'Imported {imported} server(s); failed on "{name}" ({skipped} remaining skipped): {error}',

  "form.addTitle": "Add MCP Server",
  "form.editTitle": "Edit MCP Server",
  "form.modeForm": "Form",
  "form.modeJson": "JSON Import",
  "form.name": "Server Name",
  "form.namePlaceholder": "e.g. my-mcp-server",
  "form.nameHint":
    "1–48 lowercase letters, digits, '_' or '-', starting with a letter or digit (cannot contain '__').",
  "form.transport": "Transport",
  "form.timeout": "Timeout (seconds)",
  "form.timeoutHint": "Range 1–300 seconds, default 15s.",
  "form.enabled": "Enable this server",
  "form.url": "Server URL",
  "form.urlPlaceholder": "http://127.0.0.1:7000/mcp",
  "form.urlHint":
    "Must be http:// or https:// without embedded credentials; pass tokens via headers.",
  "form.headers": "Headers (optional)",
  "form.command": "Command",
  "form.commandPlaceholder": "e.g. python or npx",
  "form.args": "Arguments (one per line)",
  "form.argsPlaceholder": "-m\nmy_mcp_server",
  "form.env": "Environment Variables (optional)",
  "form.kvKeyPlaceholder": "Key",
  "form.kvValuePlaceholder": "Value",
  "form.kvSavedPlaceholder": "Saved (leave blank to keep)",
  "form.kvAdd": "Add entry",
  "form.kvRemove": "Remove entry",
  "form.kvEmpty": "No entries configured.",
  "form.jsonLabel": "Paste mcpServers JSON",
  "form.jsonPlaceholder":
    '{\n  "mcpServers": {\n    "my-server": {\n      "transport": "http",\n      "url": "http://127.0.0.1:7000/mcp"\n    }\n  }\n}',
  "form.jsonHint":
    "Supports a top-level mcpServers object or a direct server map to import one or multiple servers.",
  "form.testButton": "Test Connection",
  "form.saveButton": "Save",
  "form.importButton": "Import & Save",
  "form.saving": "Saving…",
  "form.cancel": "Cancel",

  "form.err.invalidName":
    "Invalid server name. Use 1–48 lowercase letters, digits, '_' or '-' without '__'.",
  "form.err.duplicateName": "An MCP server named {name} already exists",
  "form.err.duplicateImport":
    "Import cancelled because MCP server(s) already exist: {name}",
  "form.err.invalidTimeout": "Timeout must be a number between 1 and 300.",
  "form.err.invalidUrl":
    "Enter a valid http:// or https:// URL without embedded credentials.",
  "form.err.missingCommand": "Command is required for stdio transport.",
  "form.err.emptyJson": "Paste JSON configuration first.",
  "form.err.invalidJson": "Invalid JSON syntax.",
  "form.err.expectedObject": "Configuration must be a JSON object.",
  "form.err.noServers": "No server entries found in JSON.",
  "form.err.entryName": 'Invalid server name "{name}".',
  "form.err.entryConfig": 'Server "{name}" config must be a JSON object.',
  "form.err.entryTransport":
    'Server "{name}" has an unsupported transport (use http or stdio).',
  "form.err.entryUrl": 'Server "{name}" requires a valid http(s) URL.',
  "form.err.entryCommand": 'Server "{name}" requires a non-empty command.',
  "form.err.entryArgs": 'Server "{name}" args must be an array of strings.',
  "form.err.entryMap":
    'Server "{name}" headers/env must be an object of string values.',
  "form.err.entryTimeout":
    'Server "{name}" timeout_s must be a number between 1 and 300.',
  "form.err.entryEnabled": 'Server "{name}" enabled must be a boolean.',

  "skills.groupTitle": "Custom Skills",
  "skills.groupHint":
    "Add custom SKILL.md folders under your skills directory and refresh to apply immediately.",
  "skills.openFolder": "Open Skills Folder",
  "skills.copyPath": "Copy Skills Folder Path",
  "skills.pathCopied": "Skills folder path copied",
  "skills.copyFailed": "Failed to copy skills folder path: {error}",
  "skills.openFailed": "Failed to open skills folder: {error}",
  "skills.refresh": "Refresh",
  "skills.refreshing": "Refreshing…",
  "skills.refreshed": "Skills refreshed",
  "skills.refreshFailed": "Failed to refresh skills: {error}",
  "skills.section.user": "User Custom",
  "skills.section.plugin": "Tool Plugins",
  "skills.section.builtin": "Built-in Skills",
  "skills.emptyUser":
    "No custom skills yet. Create <skill-name>/SKILL.md in the skills folder and click Refresh.",
  "skills.emptyGroup": "No skills in this category.",
  "skills.status.ready": "Ready",
  "skills.status.invalid": "Invalid",
  "skills.readOnlyBadge": "Read-only",
  "skills.delete": "Delete custom skill",
  "skills.deleteTitle": "Delete Custom Skill",
  "skills.deleteMessage":
    'Delete custom skill "{name}"? Its folder will be permanently removed and this cannot be undone.',
  "skills.deleteConfirm": "Delete",
  "skills.deleting": "Deleting…",
  "skills.deleted": "Deleted custom skill: {name}",
  "skills.deleteFailed": "Failed to delete custom skill: {error}",
};

const EXTENSIONS_DICTIONARIES: Record<
  Locale,
  Record<ExtensionsMessageKey, string>
> = {
  zh: ZH_EXTENSIONS_MESSAGES,
  en: EN_EXTENSIONS_MESSAGES,
};

export const translateExtensions = (
  key: ExtensionsMessageKey,
  locale: Locale,
  params?: Record<string, string | number>
): string => {
  const template = EXTENSIONS_DICTIONARIES[locale][key];
  if (!params) return template;
  return template.replace(/\{(\w+)\}/g, (_, name: string) => {
    const value = params[name];
    return value === undefined ? `{${name}}` : String(value);
  });
};

export type ExtensionsTranslator = (
  key: ExtensionsMessageKey,
  params?: Record<string, string | number>
) => string;

export function useExtensionsMessages() {
  const { locale } = useLocale();
  const te = useCallback<ExtensionsTranslator>(
    (key, params) => translateExtensions(key, locale, params),
    [locale]
  );
  return { locale, te };
}
