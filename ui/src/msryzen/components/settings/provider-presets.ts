import type { SettingsMessageKey } from "@/msryzen/i18n/settings-messages";

export type ProviderPresetId =
  | "openai"
  | "anthropic"
  | "gemini"
  | "deepseek"
  | "openrouter"
  | "ollama"
  | "custom";

export type ProviderPreset = {
  id: ProviderPresetId;
  labelKey: SettingsMessageKey;
  icon: string;
  monochromeIcon: boolean;
  defaultBaseUrl: string;
  suggestedModels: readonly string[];
  requiresApiKey: boolean;
};

export const PROVIDER_PRESETS: readonly ProviderPreset[] = [
  {
    id: "openai",
    labelKey: "model.provider.openai",
    icon: "openai",
    monochromeIcon: true,
    defaultBaseUrl: "https://api.openai.com/v1",
    suggestedModels: ["gpt-4.1", "gpt-4.1-mini", "gpt-4o", "o3", "o4-mini"],
    requiresApiKey: true,
  },
  {
    id: "anthropic",
    labelKey: "model.provider.anthropic",
    icon: "anthropic",
    monochromeIcon: true,
    defaultBaseUrl: "https://api.anthropic.com",
    suggestedModels: [
      "anthropic:claude-sonnet-4-5",
      "anthropic:claude-opus-4-1",
      "anthropic:claude-3-7-sonnet-latest",
    ],
    requiresApiKey: true,
  },
  {
    id: "gemini",
    labelKey: "model.provider.gemini",
    icon: "gemini",
    monochromeIcon: false,
    defaultBaseUrl: "https://generativelanguage.googleapis.com/v1beta/openai/",
    suggestedModels: [
      "gemini-2.5-pro",
      "gemini-2.5-flash",
      "google_genai:gemini-2.5-pro",
      "google_genai:gemini-2.5-flash",
    ],
    requiresApiKey: true,
  },
  {
    id: "deepseek",
    labelKey: "model.provider.deepseek",
    icon: "deepseek",
    monochromeIcon: false,
    defaultBaseUrl: "https://api.deepseek.com/v1",
    suggestedModels: ["deepseek-chat", "deepseek-reasoner"],
    requiresApiKey: true,
  },
  {
    id: "openrouter",
    labelKey: "model.provider.openrouter",
    icon: "openrouter",
    monochromeIcon: false,
    defaultBaseUrl: "https://openrouter.ai/api/v1",
    suggestedModels: [
      "anthropic/claude-sonnet-4",
      "openai/gpt-4.1",
      "google/gemini-2.5-pro",
      "deepseek/deepseek-chat-v3-0324",
    ],
    requiresApiKey: true,
  },
  {
    id: "ollama",
    labelKey: "model.provider.ollama",
    icon: "ollama",
    monochromeIcon: true,
    defaultBaseUrl: "http://127.0.0.1:11434/v1",
    suggestedModels: ["llama3.3", "qwen2.5", "deepseek-r1"],
    requiresApiKey: false,
  },
  {
    id: "custom",
    labelKey: "model.provider.custom",
    icon: "",
    monochromeIcon: false,
    defaultBaseUrl: "",
    suggestedModels: [],
    requiresApiKey: true,
  },
];

export const getProviderPreset = (id: ProviderPresetId): ProviderPreset =>
  PROVIDER_PRESETS.find((item) => item.id === id) ??
  PROVIDER_PRESETS[PROVIDER_PRESETS.length - 1];

const URL_HOST_MATCHERS: ReadonlyArray<{
  needle: string;
  id: ProviderPresetId;
}> = [
  { needle: "api.openai.com", id: "openai" },
  { needle: "api.anthropic.com", id: "anthropic" },
  { needle: "generativelanguage.googleapis.com", id: "gemini" },
  { needle: "api.deepseek.com", id: "deepseek" },
  { needle: "openrouter.ai", id: "openrouter" },
  { needle: "127.0.0.1:11434", id: "ollama" },
  { needle: "localhost:11434", id: "ollama" },
];

const MODEL_PREFIX_MATCHERS: ReadonlyArray<{
  prefixes: readonly string[];
  id: ProviderPresetId;
}> = [
  { prefixes: ["anthropic:", "claude-"], id: "anthropic" },
  { prefixes: ["google_genai:", "google-genai:", "gemini-"], id: "gemini" },
  { prefixes: ["deepseek:", "deepseek-"], id: "deepseek" },
  { prefixes: ["openrouter:"], id: "openrouter" },
  { prefixes: ["ollama:"], id: "ollama" },
  { prefixes: ["openai:", "gpt-", "o1", "o3", "o4"], id: "openai" },
];

export const inferProviderPresetId = (
  baseUrl: string,
  model: string
): ProviderPresetId => {
  const normalizedUrl = baseUrl.trim().toLowerCase();
  if (normalizedUrl) {
    for (const matcher of URL_HOST_MATCHERS) {
      if (normalizedUrl.includes(matcher.needle)) {
        return matcher.id;
      }
    }
    return "custom";
  }

  const normalizedModel = model.trim().toLowerCase();
  if (!normalizedModel) return "openai";
  for (const matcher of MODEL_PREFIX_MATCHERS) {
    if (matcher.prefixes.some((prefix) => normalizedModel.startsWith(prefix))) {
      return matcher.id;
    }
  }
  return "custom";
};
