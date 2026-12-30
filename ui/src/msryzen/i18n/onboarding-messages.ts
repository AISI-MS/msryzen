"use client";

import { useCallback } from "react";
import { type Locale, useLocale } from "@/msryzen/i18n";

const ZH_ONBOARDING_MESSAGES = {
  "title": "欢迎使用 MSRyzen",
  "subtitle": "3 步完成首次初始化：配置模型、添加工作区、检查本机质谱工具。",
  "step.model": "1. 模型配置",
  "step.workspace": "2. 工作区",
  "step.tools": "3. 质谱工具",
  "skipAll": "跳过向导",
  "back": "上一步",
  "next": "下一步",
  "finish": "开始使用",

  "model.heading": "连接大语言模型",
  "model.hint": "填入 OpenAI 兼容网关地址、模型 ID 与 API Key。已有配置可直接跳过。",
  "model.ready": "模型已配置：{model}",
  "model.preset": "常用预设",
  "model.baseUrl": "接口地址（Base URL）",
  "model.modelId": "模型 ID",
  "model.apiKey": "API Key",
  "model.apiKeyKeep": "留空以保持已保存的 API Key",
  "model.saveNext": "保存并下一步",
  "model.saving": "保存中…",
  "model.saved": "模型配置已保存",
  "model.errIncomplete": "请填写模型 ID 与 API Key（本地 Ollama 可不填 Key）。",

  "ws.heading": "添加数据工作区",
  "ws.hint": "选择一个包含质谱数据（mzML / raw / FASTA 等）的本地目录作为项目工作区。",
  "ws.add": "选择工作区目录",
  "ws.empty": "暂未添加工作区，点击下方按钮选择目录（也可稍后在左侧边栏添加）。",
  "ws.added": "已添加工作区",
  "ws.folderTitle": "选择工作区目录",

  "tools.heading": "检查本机质谱工具",
  "tools.hint": "开源便携工具支持一键下载与 SHA-256 校验；电脑里已有安装（任意版本/目录）可直接点「浏览」注册；受许可或安装器限制的工具可点「官方下载」。",
  "tools.summary": "就绪 {ready} / {total} · 缺失 {missing}",
  "tools.refresh": "重新检测",
  "tools.browseRegister": "浏览注册",
  "tools.folderTitle": "选择工具目录",
  "tools.pathSaved": "已注册 {tool}",
  "tools.pathNotDetected": "已保存路径，但在该目录下未检测到 {tool} 可执行文件，请核对是否选错工具目录。",
} as const;

export type OnboardingMessageKey = keyof typeof ZH_ONBOARDING_MESSAGES;

const EN_ONBOARDING_MESSAGES: Record<OnboardingMessageKey, string> = {
  "title": "Welcome to MSRyzen",
  "subtitle": "Finish first-time setup in 3 steps: connect a model, pick a workspace, and check local MS tools.",
  "step.model": "1. Model",
  "step.workspace": "2. Workspace",
  "step.tools": "3. Tools",
  "skipAll": "Skip setup",
  "back": "Back",
  "next": "Next",
  "finish": "Start using MSRyzen",

  "model.heading": "Connect an LLM",
  "model.hint": "Enter an OpenAI-compatible Base URL, Model ID, and API Key. Skip if already configured.",
  "model.ready": "Model configured: {model}",
  "model.preset": "Quick preset",
  "model.baseUrl": "Base URL",
  "model.modelId": "Model ID",
  "model.apiKey": "API Key",
  "model.apiKeyKeep": "Leave blank to keep saved key",
  "model.saveNext": "Save & Continue",
  "model.saving": "Saving…",
  "model.saved": "Model settings saved",
  "model.errIncomplete": "Enter both a Model ID and an API Key (key optional for local Ollama).",

  "ws.heading": "Add a Project Workspace",
  "ws.hint": "Select a local folder containing your MS data (mzML, raw, FASTA, etc.).",
  "ws.add": "Select Workspace Folder",
  "ws.empty": "No workspace registered yet. Pick a folder below or add one later from the sidebar.",
  "ws.added": "Workspace added",
  "ws.folderTitle": "Select Workspace Folder",

  "tools.heading": "Check Mass Spectrometry Tools",
  "tools.hint": "Supported open-source tools install with one click and SHA-256 verification. Already installed on this PC? Click Browse to register any version/folder, or open official download links.",
  "tools.summary": "Ready {ready} / {total} · Missing {missing}",
  "tools.refresh": "Refresh",
  "tools.browseRegister": "Browse",
  "tools.folderTitle": "Select Tool Folder",
  "tools.pathSaved": "Registered {tool}",
  "tools.pathNotDetected": "Path saved, but no executable for {tool} was found in that folder. Check that you selected the right tool directory.",
};

const DICT: Record<Locale, Record<OnboardingMessageKey, string>> = {
  zh: ZH_ONBOARDING_MESSAGES,
  en: EN_ONBOARDING_MESSAGES,
};

export type OnboardingTranslator = (
  key: OnboardingMessageKey,
  vars?: Record<string, string | number>
) => string;

export const useOnboardingMessages = (): { to: OnboardingTranslator } => {
  const { locale } = useLocale();
  const to = useCallback<OnboardingTranslator>(
    (key, vars) => {
      let text = DICT[locale][key] ?? key;
      if (vars) {
        for (const [k, v] of Object.entries(vars)) {
          text = text.replaceAll(`{${k}}`, String(v));
        }
      }
      return text;
    },
    [locale]
  );
  return { to };
};
