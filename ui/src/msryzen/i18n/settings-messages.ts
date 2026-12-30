"use client";

import { useCallback } from "react";
import { type Locale, useLocale } from "@/msryzen/i18n";

const ZH_SETTINGS_MESSAGES = {
  "shell.title": "设置",
  "shell.description": "管理模型连接、本机质谱工具、扩展（MCP 与技能）与外观语言。",
  "shell.navAria": "设置分区导航",
  "shell.nav.appearance": "外观与语言",
  "shell.nav.model": "模型配置",
  "shell.nav.tools": "工具管理",
  "shell.nav.extensions": "扩展",
  "shell.nav.preferences": "用户偏好",
  "shell.nav.experience": "已学经验",
  "shell.loading": "正在加载设置…",
  "shell.loadFailed": "加载设置失败：{error}",

  "appearance.title": "外观与语言",
  "appearance.themeGroup": "主题外观",
  "appearance.themeHint": "选择界面配色模式，切换后立即生效。",
  "appearance.theme.system": "跟随系统",
  "appearance.theme.light": "浅色",
  "appearance.theme.dark": "深色",
  "appearance.themeAria": "选择主题外观",
  "appearance.languageGroup": "界面语言",
  "appearance.languageTitle": "显示语言",
  "appearance.languageHint": "立即切换全站中英文界面文案与日期格式。",
  "appearance.languageAria": "选择界面语言",
  "appearance.language.zh": "简体中文",
  "appearance.language.en": "English",

  "preferences.title": "用户偏好（长期记忆）",
  "preferences.subtitle":
    "存储跨工作区生效的个人默认习惯（如线程上限、回复语言与格式），每轮自动加载。单次实验数值与工具调优规律由系统另行归档至「已学经验」，请勿堆入此处。",
  "preferences.placeholder":
    "例如：\n- 默认将质谱工具线程数限制为 4\n- 结果摘要优先使用中文简洁列表",
  "preferences.bytes": "{used} / {max} B",
  "preferences.tooLarge": "内容超过最大字节限制（{max} B），请精简后再保存。",
  "preferences.save": "保存偏好",
  "preferences.saving": "保存中…",
  "preferences.saved": "已保存用户偏好",
  "preferences.saveFailed": "保存失败：{error}",
  "preferences.loadFailed": "加载用户偏好失败：{error}",
  "preferences.clear": "清空",
  "preferences.cleared": "已清空用户偏好",

  "model.title": "模型配置",
  "model.providerGroup": "模型供应商预设",
  "model.providerHint":
    "选择常用供应商以填充默认接口地址与推荐模型，或选择自定义兼容网关。",
  "model.provider.openai": "OpenAI",
  "model.provider.anthropic": "Anthropic",
  "model.provider.gemini": "Gemini",
  "model.provider.deepseek": "DeepSeek",
  "model.provider.openrouter": "OpenRouter",
  "model.provider.ollama": "Ollama（本地）",
  "model.provider.custom": "自定义兼容网关",
  "model.connectionGroup": "连接与凭证",
  "model.baseUrl": "接口地址（Base URL）",
  "model.baseUrlPlaceholder": "https://api.example.com/v1",
  "model.baseUrlHint":
    "OpenAI 兼容接口地址；留空时使用官方默认端点。",
  "model.restoreDefaultUrl": "恢复默认地址",
  "model.modelId": "模型标识（Model ID）",
  "model.modelIdPlaceholder": "输入或选择模型 ID，如 gpt-4.1、deepseek-chat",
  "model.modelIdHint":
    "可从下拉建议中选择，也可直接输入任意兼容模型 ID。",
  "model.apiKey": "API Key",
  "model.apiKeyPlaceholder": "输入 API Key",
  "model.apiKeyOptionalHint":
    "本地 Ollama 通常无需 API Key，留空即可。",
  "model.apiKeyConfigured": "已配置",
  "model.apiKeyChange": "更改密钥",
  "model.apiKeyClear": "清除密钥",
  "model.apiKeyClearing": "清除中…",
  "model.apiKeyKeep": "保持现有密钥",
  "model.apiKeyShow": "显示密钥",
  "model.apiKeyHide": "隐藏密钥",
  "model.apiKeyCleared": "已清除保存的 API Key",
  "model.apiKeyClearFailed": "清除 API Key 失败：{error}",
  "model.advanced": "高级设置",
  "model.maxInputTokens": "最大输入 Token 数（可选）",
  "model.maxInputTokensPlaceholder": "例如 128000（留空使用模型默认上下文上限）",
  "model.maxInputTokensHint":
    "对话超出上限时会自动整理历史上下文；留空使用模型默认上限。",
  "model.invalidMaxTokens": "最大输入 Token 数必须为正整数。",
  "model.unconfiguredTitle": "模型尚未完成配置",
  "model.unconfiguredBoth":
    "请先填写模型标识与 API Key 并保存，以开始对话分析。",
  "model.unconfiguredModel": "请填写模型标识（Model ID）后保存。",
  "model.unconfiguredKey": "当前供应商需要填写 API Key 后保存。",
  "model.save": "保存模型配置",
  "model.saving": "保存中…",
  "model.saved": "模型配置已保存",
  "model.saveFailed": "保存模型配置失败：{error}",

  "tools.title": "工具管理",
  "tools.counts": "总计 {total} · 就绪 {ready} · 缺失 {missing}",
  "tools.searchPlaceholder": "搜索工具名、路径或诊断信息…",
  "tools.searchAria": "搜索质谱工具",
  "tools.filterAria": "按状态筛选工具",
  "tools.filter.all": "全部",
  "tools.filter.ready": "就绪",
  "tools.filter.missing": "缺失",
  "tools.filter.custom": "自定义",
  "tools.refresh": "重新检测",
  "tools.refreshing": "检测中…",
  "tools.refreshed": "工具状态已刷新",
  "tools.refreshFailed": "刷新工具状态失败：{error}",
  "tools.column.tool": "工具",
  "tools.column.status": "状态与来源",
  "tools.column.path": "安装路径与操作",
  "tools.status.ready": "就绪",
  "tools.status.missing": "缺失",
  "tools.status.disabled": "已停用",
  "tools.source.user_location": "自定义路径",
  "tools.source.config_location": "默认配置",
  "tools.source.managed": "内置目录",
  "tools.source.path": "系统已安装",
  "tools.source.missing": "未检测到",
  "tools.builtInNoPath": "内置自带工具，无需配置路径",
  "tools.badge.custom": "自定义",
  "tools.pathPlaceholder": "输入可执行文件或安装目录路径…",
  "tools.pathAria": "{tool} 路径",
  "tools.browse": "浏览",
  "tools.savePath": "保存",
  "tools.savingPath": "保存中…",
  "tools.clearPath": "清除手动路径",
  "tools.pathSaved": "已更新 {tool} 路径",
  "tools.pathNotDetected": "已保存路径，但在该目录下未检测到 {tool} 可执行文件，请核对是否选错目录。",
  "tools.pathCleared": "已清除 {tool} 手动路径",
  "tools.pathSaveFailed": "保存工具路径失败：{error}",
  "tools.folderTitle": "选择工具目录",
  "tools.delete": "删除自定义工具",
  "tools.deleteTitle": "删除自定义工具",
  "tools.deleteMessage":
    "确认删除自定义工具「{id}」？删除后将无法在对话中调用，且不可撤销。",
  "tools.deleteConfirm": "确认删除",
  "tools.deleting": "删除中…",
  "tools.deleted": "已删除自定义工具：{id}",
  "tools.deleteFailed": "删除自定义工具失败：{error}",
  "tools.install": "一键安装",
  "tools.installing": "安装中…",
  "tools.progress.downloading": "下载中 {pct}",
  "tools.progress.downloadingUnknown": "下载中 {loaded}",
  "tools.progress.verifying": "正在校验 SHA-256…",
  "tools.progress.extracting": "正在解压并检测…",
  "tools.version.match": "实测 {version}",
  "tools.version.mismatch": "实测 {detected}（协议预期 {expected}），参数可能存在差异",
  "tools.installed": "已安装 {tool}，校验通过并就绪",
  "tools.installFailed": "安装 {tool} 失败：{error}",
  "tools.downloadLink": "官方下载",
  "tools.hint":
    "检测优先级：自定义路径 → 内置管理目录 → 系统 PATH。若电脑已装任意版本或非默认目录，点击「浏览」选择安装目录或可执行文件并保存；开源便携工具支持一键下载与 SHA256 校验安装。",
  "tools.empty": "暂未检测到质谱分析工具。",
  "tools.emptyFiltered": "当前搜索或筛选条件下没有匹配的工具。",

  "folder.pathPlaceholder": "输入目录路径并回车跳转…",
  "folder.pathAria": "目录路径输入",
  "folder.go": "前往",

  "shell.openGuide": "首次使用向导",
  "common.cancel": "取消",
} as const;

export type SettingsMessageKey = keyof typeof ZH_SETTINGS_MESSAGES;

const EN_SETTINGS_MESSAGES: Record<SettingsMessageKey, string> = {
  "shell.title": "Settings",
  "shell.description":
    "Manage model connection, local mass spectrometry tools, extensions (MCP & skills), and appearance.",
  "shell.navAria": "Settings sections",
  "shell.nav.appearance": "Appearance",
  "shell.nav.model": "Model",
  "shell.nav.tools": "Tools",
  "shell.nav.extensions": "Extensions",
  "shell.nav.preferences": "Preferences",
  "shell.nav.experience": "Learned Experience",
  "shell.loading": "Loading settings…",
  "shell.loadFailed": "Failed to load settings: {error}",

  "appearance.title": "Appearance & Language",
  "appearance.themeGroup": "Theme",
  "appearance.themeHint":
    "Choose your interface color mode. Changes apply immediately.",
  "appearance.theme.system": "System",
  "appearance.theme.light": "Light",
  "appearance.theme.dark": "Dark",
  "appearance.themeAria": "Choose theme mode",
  "appearance.languageGroup": "Language",
  "appearance.languageTitle": "Display Language",
  "appearance.languageHint":
    "Switch interface copy and formatting immediately across the app.",
  "appearance.languageAria": "Choose display language",
  "appearance.language.zh": "简体中文",
  "appearance.language.en": "English",

  "preferences.title": "User Preferences (Memory)",
  "preferences.subtitle":
    "Global personal defaults loaded on every turn across workspaces (e.g. thread limits, language, summary style). Experiment numbers and optimization priors live separately in Learned Experience.",
  "preferences.placeholder":
    "Example:\n- Default threads to 4 for MS tools unless specified\n- Present final summaries as concise bullet points",
  "preferences.bytes": "{used} / {max} B",
  "preferences.tooLarge": "Content exceeds the {max} B limit. Shorten before saving.",
  "preferences.save": "Save Preferences",
  "preferences.saving": "Saving…",
  "preferences.saved": "Preferences saved",
  "preferences.saveFailed": "Failed to save: {error}",
  "preferences.loadFailed": "Failed to load preferences: {error}",
  "preferences.clear": "Clear",
  "preferences.cleared": "Preferences cleared",

  "model.title": "Model Configuration",
  "model.providerGroup": "Provider Presets",
  "model.providerHint":
    "Pick a provider to fill its default endpoint and model suggestions, or use a custom compatible gateway.",
  "model.provider.openai": "OpenAI",
  "model.provider.anthropic": "Anthropic",
  "model.provider.gemini": "Gemini",
  "model.provider.deepseek": "DeepSeek",
  "model.provider.openrouter": "OpenRouter",
  "model.provider.ollama": "Ollama (Local)",
  "model.provider.custom": "Custom Compatible",
  "model.connectionGroup": "Connection & Credentials",
  "model.baseUrl": "Base URL",
  "model.baseUrlPlaceholder": "https://api.example.com/v1",
  "model.baseUrlHint":
    "OpenAI-compatible API endpoint; leave empty to use the official default.",
  "model.restoreDefaultUrl": "Restore default URL",
  "model.modelId": "Model ID",
  "model.modelIdPlaceholder": "Select or type any model ID, e.g. gpt-4.1",
  "model.modelIdHint":
    "Choose from suggestions or type any custom model identifier freely.",
  "model.apiKey": "API Key",
  "model.apiKeyPlaceholder": "Enter API key",
  "model.apiKeyOptionalHint":
    "Local Ollama usually does not require an API key.",
  "model.apiKeyConfigured": "Configured",
  "model.apiKeyChange": "Change key",
  "model.apiKeyClear": "Clear key",
  "model.apiKeyClearing": "Clearing…",
  "model.apiKeyKeep": "Keep saved key",
  "model.apiKeyShow": "Show API key",
  "model.apiKeyHide": "Hide API key",
  "model.apiKeyCleared": "Saved API key cleared",
  "model.apiKeyClearFailed": "Failed to clear API key: {error}",
  "model.advanced": "Advanced Settings",
  "model.maxInputTokens": "Max Input Tokens (optional)",
  "model.maxInputTokensPlaceholder":
    "e.g. 128000 (leave blank for model default)",
  "model.maxInputTokensHint":
    "Long conversations are summarized automatically above this limit; leave blank for the model default.",
  "model.invalidMaxTokens": "Max input tokens must be a positive integer.",
  "model.unconfiguredTitle": "Model configuration incomplete",
  "model.unconfiguredBoth":
    "Enter a model ID and API key, then save to start analyzing.",
  "model.unconfiguredModel": "Enter a model ID and save to enable chat.",
  "model.unconfiguredKey": "Enter an API key for this provider and save.",
  "model.save": "Save Model Settings",
  "model.saving": "Saving…",
  "model.saved": "Model settings saved",
  "model.saveFailed": "Failed to save model settings: {error}",

  "tools.title": "Tool Management",
  "tools.counts": "Total {total} · Ready {ready} · Missing {missing}",
  "tools.searchPlaceholder": "Search by tool name, path, or diagnostics…",
  "tools.searchAria": "Search mass spectrometry tools",
  "tools.filterAria": "Filter tools by status",
  "tools.filter.all": "All",
  "tools.filter.ready": "Ready",
  "tools.filter.missing": "Missing",
  "tools.filter.custom": "Custom",
  "tools.refresh": "Refresh",
  "tools.refreshing": "Refreshing…",
  "tools.refreshed": "Tool status refreshed",
  "tools.refreshFailed": "Failed to refresh tool status: {error}",
  "tools.column.tool": "Tool",
  "tools.column.status": "Status & Source",
  "tools.column.path": "Path & Actions",
  "tools.status.ready": "Ready",
  "tools.status.missing": "Missing",
  "tools.status.disabled": "Disabled",
  "tools.source.user_location": "Custom path",
  "tools.source.config_location": "Default config",
  "tools.source.managed": "Bundled",
  "tools.source.path": "System installed",
  "tools.source.missing": "Not found",
  "tools.builtInNoPath": "Built-in tool — no path configuration needed",
  "tools.badge.custom": "Custom",
  "tools.pathPlaceholder": "Enter executable or directory path…",
  "tools.pathAria": "Path for {tool}",
  "tools.browse": "Browse",
  "tools.savePath": "Save",
  "tools.savingPath": "Saving…",
  "tools.clearPath": "Clear manual path",
  "tools.pathSaved": "Updated path for {tool}",
  "tools.pathNotDetected": "Path saved, but no executable for {tool} was found in that folder.",
  "tools.pathCleared": "Cleared manual path for {tool}",
  "tools.pathSaveFailed": "Failed to save tool path: {error}",
  "tools.folderTitle": "Select Tool Folder",
  "tools.delete": "Delete custom tool",
  "tools.deleteTitle": "Delete Custom Tool",
  "tools.deleteMessage":
    'Delete custom tool "{id}"? It will no longer be available in conversations, and this cannot be undone.',
  "tools.deleteConfirm": "Delete",
  "tools.deleting": "Deleting…",
  "tools.deleted": "Deleted custom tool: {id}",
  "tools.deleteFailed": "Failed to delete custom tool: {error}",
  "tools.install": "Install",
  "tools.installing": "Installing…",
  "tools.progress.downloading": "Downloading {pct}",
  "tools.progress.downloadingUnknown": "Downloading {loaded}",
  "tools.progress.verifying": "Verifying SHA-256…",
  "tools.progress.extracting": "Extracting & probing…",
  "tools.version.match": "Detected {version}",
  "tools.version.mismatch": "Detected {detected} (expected {expected}) — CLI flags may differ",
  "tools.installed": "Installed and verified {tool}",
  "tools.installFailed": "Failed to install {tool}: {error}",
  "tools.downloadLink": "Download",
  "tools.hint":
    "Lookup order: Custom path → Managed dir → System PATH. If a tool is already installed at a custom path or version, click Browse to register it; supported open-source tools can be downloaded and SHA256-verified with one click.",
  "tools.empty": "No mass spectrometry analysis tools detected.",
  "tools.emptyFiltered": "No tools match the current search or filter.",

  "folder.pathPlaceholder": "Type a folder path and press Enter…",
  "folder.pathAria": "Folder path input",
  "folder.go": "Go",

  "shell.openGuide": "Setup guide",
  "common.cancel": "Cancel",
};

const SETTINGS_DICTIONARIES: Record<
  Locale,
  Record<SettingsMessageKey, string>
> = {
  zh: ZH_SETTINGS_MESSAGES,
  en: EN_SETTINGS_MESSAGES,
};

export const translateSettings = (
  key: SettingsMessageKey,
  locale: Locale,
  params?: Record<string, string | number>
): string => {
  const template = SETTINGS_DICTIONARIES[locale][key];
  if (!params) return template;
  return template.replace(/\{(\w+)\}/g, (_, name: string) => {
    const value = params[name];
    return value === undefined ? `{${name}}` : String(value);
  });
};

export type SettingsTranslator = (
  key: SettingsMessageKey,
  params?: Record<string, string | number>
) => string;

export function useSettingsMessages() {
  const { locale, setLocale } = useLocale();
  const ts = useCallback<SettingsTranslator>(
    (key, params) => translateSettings(key, locale, params),
    [locale]
  );
  return { locale, setLocale, ts };
}
