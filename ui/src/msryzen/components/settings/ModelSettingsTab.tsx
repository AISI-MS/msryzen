"use client";

import React, { useEffect, useState } from "react";
import {
  AlertTriangle,
  ChevronDown,
  ChevronRight,
  KeyRound,
  Loader2,
  RotateCcw,
  Server,
} from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { cn } from "@/lib/utils";
import {
  type SettingsTranslator,
  useSettingsMessages,
} from "@/msryzen/i18n/settings-messages";
import {
  getProviderPreset,
  inferProviderPresetId,
  PROVIDER_PRESETS,
  type ProviderPreset,
  type ProviderPresetId,
} from "./provider-presets";
import {
  PasswordField,
  SettingsGroup,
  SettingsPageFrame,
} from "./SettingsPrimitives";

export type ModelSettingsTabProps = {
  loadRevision: number;
  model: string;
  baseUrl: string;
  apiKey: string;
  hasApiKey: boolean;
  apiKeyMasked: string | null;
  maxInputTokens: string;
  saving: boolean;
  clearingKey: boolean;
  errorMessage: string | null;
  onModelChange: (value: string) => void;
  onBaseUrlChange: (value: string) => void;
  onApiKeyChange: (value: string) => void;
  onMaxInputTokensChange: (value: string) => void;
  onSave: () => void;
  onClearApiKey: () => void;
};

type ProviderIconProps = {
  preset: ProviderPreset;
};

function ProviderIcon(props: ProviderIconProps) {
  const { preset } = props;
  if (!preset.icon) {
    return (
      <Server
        className="h-4 w-4 shrink-0 text-fg-muted"
        aria-hidden
      />
    );
  }
  return (
    <img
      src={`/provider-icons/${preset.icon}.svg`}
      alt=""
      aria-hidden
      className={cn(
        "h-4 w-4 shrink-0",
        preset.monochromeIcon && "dark:invert"
      )}
    />
  );
}

type ProviderPresetGridProps = {
  selectedId: ProviderPresetId;
  disabled: boolean;
  ts: SettingsTranslator;
  onSelect: (preset: ProviderPreset) => void;
};

function ProviderPresetGrid(props: ProviderPresetGridProps) {
  const { selectedId, disabled, ts, onSelect } = props;
  return (
    <div
      role="radiogroup"
      aria-label={ts("model.providerGroup")}
      className="grid grid-cols-2 gap-2 p-4 sm:grid-cols-3 lg:grid-cols-4"
    >
      {PROVIDER_PRESETS.map((preset) => {
        const active = selectedId === preset.id;
        return (
          <button
            key={preset.id}
            type="button"
            role="radio"
            aria-checked={active}
            disabled={disabled}
            data-testid={`provider-preset-${preset.id}`}
            onClick={() => onSelect(preset)}
            className={cn(
              "flex items-center gap-2 rounded-lg border px-3 py-2 text-left text-[13px] transition-colors outline-none hover:bg-hover focus-visible:ring-2 focus-visible:ring-ring disabled:opacity-50",
              active
                ? "border-foreground bg-selected font-medium text-foreground"
                : "border-line bg-card text-fg-muted hover:text-foreground"
            )}
          >
            <ProviderIcon preset={preset} />
            <span className="truncate">{ts(preset.labelKey)}</span>
          </button>
        );
      })}
    </div>
  );
}

type UnconfiguredBannerProps = {
  missingModel: boolean;
  missingKey: boolean;
  ts: SettingsTranslator;
};

function UnconfiguredBanner(props: UnconfiguredBannerProps) {
  const { missingModel, missingKey, ts } = props;
  if (!missingModel && !missingKey) return null;

  let detailKey:
    | "model.unconfiguredBoth"
    | "model.unconfiguredModel"
    | "model.unconfiguredKey" = "model.unconfiguredKey";
  if (missingModel && missingKey) {
    detailKey = "model.unconfiguredBoth";
  } else if (missingModel) {
    detailKey = "model.unconfiguredModel";
  }

  return (
    <div
      role="status"
      data-testid="model-unconfigured-banner"
      className="flex items-start gap-2.5 rounded-xl border border-warning/30 bg-warning-soft px-4 py-3 text-xs text-warning"
    >
      <AlertTriangle
        className="mt-0.5 h-4 w-4 shrink-0"
        aria-hidden
      />
      <div className="flex flex-col gap-0.5">
        <span className="font-medium">{ts("model.unconfiguredTitle")}</span>
        <span className="opacity-90">{ts(detailKey)}</span>
      </div>
    </div>
  );
}

type ApiKeyFieldProps = {
  apiKey: string;
  hasApiKey: boolean;
  apiKeyMasked: string | null;
  editingKey: boolean;
  requiresApiKey: boolean;
  busy: boolean;
  clearingKey: boolean;
  ts: SettingsTranslator;
  onApiKeyChange: (value: string) => void;
  onStartEdit: () => void;
  onCancelEdit: () => void;
  onClearApiKey: () => void;
};

function ApiKeyField(props: ApiKeyFieldProps) {
  const {
    apiKey,
    hasApiKey,
    apiKeyMasked,
    editingKey,
    requiresApiKey,
    busy,
    clearingKey,
    ts,
    onApiKeyChange,
    onStartEdit,
    onCancelEdit,
    onClearApiKey,
  } = props;
  const showSavedState = hasApiKey && !editingKey;

  return (
    <div className="flex flex-col gap-1.5 px-4 py-3.5">
      <div className="flex items-center justify-between gap-2">
        <Label
          htmlFor="msryzen-settings-api-key"
          className="text-[13px] font-medium"
        >
          {ts("model.apiKey")}
        </Label>
        {hasApiKey && editingKey && (
          <Button
            type="button"
            variant="ghost"
            size="sm"
            disabled={busy}
            onClick={onCancelEdit}
            className="h-7 px-2 text-xs text-fg-muted"
          >
            {ts("model.apiKeyKeep")}
          </Button>
        )}
      </div>

      {showSavedState ? (
        <div
          data-testid="model-api-key-saved"
          className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-line bg-surface-2 px-3 py-2"
        >
          <div className="flex items-center gap-2 text-[13px]">
            <KeyRound
              className="h-3.5 w-3.5 text-success"
              aria-hidden
            />
            <span className="font-medium text-foreground">
              {ts("model.apiKeyConfigured")}
            </span>
            <code className="rounded bg-muted px-1.5 py-0.5 font-mono text-xs text-fg-muted">
              {apiKeyMasked ?? "••••"}
            </code>
          </div>
          <div className="flex items-center gap-1.5">
            <Button
              type="button"
              variant="outline"
              size="sm"
              disabled={busy}
              data-testid="model-api-key-change"
              onClick={onStartEdit}
              className="h-7 px-2.5 text-xs"
            >
              {ts("model.apiKeyChange")}
            </Button>
            <Button
              type="button"
              variant="ghost"
              size="sm"
              disabled={busy}
              data-testid="model-api-key-clear"
              onClick={onClearApiKey}
              className="h-7 px-2.5 text-xs text-destructive hover:text-destructive"
            >
              {clearingKey
                ? ts("model.apiKeyClearing")
                : ts("model.apiKeyClear")}
            </Button>
          </div>
        </div>
      ) : (
        <PasswordField
          id="msryzen-settings-api-key"
          value={apiKey}
          placeholder={ts("model.apiKeyPlaceholder")}
          disabled={busy}
          showLabel={ts("model.apiKeyShow")}
          hideLabel={ts("model.apiKeyHide")}
          onChange={onApiKeyChange}
        />
      )}

      {!requiresApiKey && (
        <p className="text-xs text-fg-subtle">
          {ts("model.apiKeyOptionalHint")}
        </p>
      )}
    </div>
  );
}

type AdvancedModelSectionProps = {
  maxInputTokens: string;
  busy: boolean;
  ts: SettingsTranslator;
  onMaxInputTokensChange: (value: string) => void;
};

function AdvancedModelSection(props: AdvancedModelSectionProps) {
  const { maxInputTokens, busy, ts, onMaxInputTokensChange } = props;
  const [expanded, setExpanded] = useState(false);

  return (
    <div className="rounded-xl border border-line bg-card">
      <button
        type="button"
        aria-expanded={expanded}
        data-testid="model-advanced-toggle"
        onClick={() => setExpanded((prev) => !prev)}
        className="flex w-full items-center gap-2 px-4 py-3 text-left text-[13px] font-medium text-foreground transition-colors hover:bg-hover"
      >
        {expanded ? (
          <ChevronDown className="h-4 w-4 text-fg-muted" aria-hidden />
        ) : (
          <ChevronRight className="h-4 w-4 text-fg-muted" aria-hidden />
        )}
        <span>{ts("model.advanced")}</span>
      </button>
      {expanded && (
        <div className="flex flex-col gap-1.5 border-t border-line px-4 py-3.5">
          <Label
            htmlFor="msryzen-settings-max-tokens"
            className="text-[13px] font-medium"
          >
            {ts("model.maxInputTokens")}
          </Label>
          <Input
            id="msryzen-settings-max-tokens"
            inputMode="numeric"
            disabled={busy}
            value={maxInputTokens}
            onChange={(event) => onMaxInputTokensChange(event.target.value)}
            placeholder={ts("model.maxInputTokensPlaceholder")}
            className="shadow-none"
          />
          <p className="text-xs text-fg-subtle">
            {ts("model.maxInputTokensHint")}
          </p>
        </div>
      )}
    </div>
  );
}

type ConnectionFieldsProps = {
  model: string;
  baseUrl: string;
  apiKey: string;
  hasApiKey: boolean;
  apiKeyMasked: string | null;
  editingKey: boolean;
  activePreset: ProviderPreset;
  busy: boolean;
  clearingKey: boolean;
  ts: SettingsTranslator;
  onModelChange: (value: string) => void;
  onBaseUrlChange: (value: string) => void;
  onApiKeyChange: (value: string) => void;
  onStartEditKey: () => void;
  onCancelEditKey: () => void;
  onClearApiKey: () => void;
};

function ConnectionFields(props: ConnectionFieldsProps) {
  const {
    model,
    baseUrl,
    apiKey,
    hasApiKey,
    apiKeyMasked,
    editingKey,
    activePreset,
    busy,
    clearingKey,
    ts,
    onModelChange,
    onBaseUrlChange,
    onApiKeyChange,
    onStartEditKey,
    onCancelEditKey,
    onClearApiKey,
  } = props;
  const canRestoreDefaultUrl =
    Boolean(activePreset.defaultBaseUrl) &&
    baseUrl.trim() !== activePreset.defaultBaseUrl;

  return (
    <SettingsGroup title={ts("model.connectionGroup")}>
      <div className="flex flex-col gap-1.5 px-4 py-3.5">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <Label
            htmlFor="msryzen-settings-base-url"
            className="text-[13px] font-medium"
          >
            {ts("model.baseUrl")}
          </Label>
          {activePreset.defaultBaseUrl && (
            <Button
              type="button"
              variant="ghost"
              size="sm"
              disabled={busy || !canRestoreDefaultUrl}
              data-testid="model-restore-default-url"
              onClick={() => onBaseUrlChange(activePreset.defaultBaseUrl)}
              className="h-7 gap-1 px-2 text-xs text-fg-muted"
            >
              <RotateCcw className="h-3 w-3" aria-hidden />
              <span>{ts("model.restoreDefaultUrl")}</span>
            </Button>
          )}
        </div>
        <Input
          id="msryzen-settings-base-url"
          type="url"
          disabled={busy}
          value={baseUrl}
          onChange={(event) => onBaseUrlChange(event.target.value)}
          placeholder={
            activePreset.defaultBaseUrl || ts("model.baseUrlPlaceholder")
          }
          className="shadow-none"
        />
        <p className="text-xs text-fg-subtle">{ts("model.baseUrlHint")}</p>
      </div>

      <div className="flex flex-col gap-1.5 px-4 py-3.5">
        <Label
          htmlFor="msryzen-settings-model"
          className="text-[13px] font-medium"
        >
          {ts("model.modelId")}
        </Label>
        <Input
          id="msryzen-settings-model"
          list="msryzen-model-presets"
          disabled={busy}
          value={model}
          onChange={(event) => onModelChange(event.target.value)}
          placeholder={
            activePreset.suggestedModels[0] ?? ts("model.modelIdPlaceholder")
          }
          className="shadow-none"
        />
        <datalist id="msryzen-model-presets">
          {activePreset.suggestedModels.map((candidate) => (
            <option
              key={candidate}
              value={candidate}
            />
          ))}
        </datalist>
        <p className="text-xs text-fg-subtle">{ts("model.modelIdHint")}</p>
      </div>

      <ApiKeyField
        apiKey={apiKey}
        hasApiKey={hasApiKey}
        apiKeyMasked={apiKeyMasked}
        editingKey={editingKey}
        requiresApiKey={activePreset.requiresApiKey}
        busy={busy}
        clearingKey={clearingKey}
        ts={ts}
        onApiKeyChange={onApiKeyChange}
        onStartEdit={onStartEditKey}
        onCancelEdit={onCancelEditKey}
        onClearApiKey={onClearApiKey}
      />
    </SettingsGroup>
  );
}

export function ModelSettingsTab(props: ModelSettingsTabProps) {
  const {
    loadRevision,
    model,
    baseUrl,
    apiKey,
    hasApiKey,
    apiKeyMasked,
    maxInputTokens,
    saving,
    clearingKey,
    errorMessage,
    onModelChange,
    onBaseUrlChange,
    onApiKeyChange,
    onMaxInputTokensChange,
    onSave,
    onClearApiKey,
  } = props;
  const { ts } = useSettingsMessages();
  const [selectedPresetId, setSelectedPresetId] = useState<ProviderPresetId>(
    () => inferProviderPresetId(baseUrl, model)
  );
  const [editingKey, setEditingKey] = useState(false);

  // Re-sync inferred preset and reset editing state whenever fresh backend settings load.
  useEffect(() => {
    setSelectedPresetId(inferProviderPresetId(baseUrl, model));
    setEditingKey(false);
    // eslint-disable-next-line react-hooks/exhaustive-deps -- keyed on loadRevision so manual preset picks persist while editing
  }, [loadRevision]);

  const activePreset = getProviderPreset(selectedPresetId);
  const busy = saving || clearingKey;
  const missingModel = !model.trim();
  const missingKey =
    activePreset.requiresApiKey && !hasApiKey && !apiKey.trim();

  const handleSelectPreset = (preset: ProviderPreset) => {
    setSelectedPresetId(preset.id);
    if (preset.defaultBaseUrl) {
      onBaseUrlChange(preset.defaultBaseUrl);
    }
  };

  const handleFormSubmit = (event: React.FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    onSave();
  };

  return (
    <SettingsPageFrame title={ts("model.title")}>
      <form
        onSubmit={handleFormSubmit}
        className="flex flex-col gap-5"
      >
        <UnconfiguredBanner
          missingModel={missingModel}
          missingKey={missingKey}
          ts={ts}
        />

        {errorMessage && (
          <p
            role="alert"
            className="rounded-xl border border-danger/30 bg-danger-soft px-4 py-2.5 text-xs text-danger"
          >
            {errorMessage}
          </p>
        )}

        <SettingsGroup
          title={ts("model.providerGroup")}
          hint={ts("model.providerHint")}
        >
          <ProviderPresetGrid
            selectedId={selectedPresetId}
            disabled={busy}
            ts={ts}
            onSelect={handleSelectPreset}
          />
        </SettingsGroup>

        <ConnectionFields
          model={model}
          baseUrl={baseUrl}
          apiKey={apiKey}
          hasApiKey={hasApiKey}
          apiKeyMasked={apiKeyMasked}
          editingKey={editingKey}
          activePreset={activePreset}
          busy={busy}
          clearingKey={clearingKey}
          ts={ts}
          onModelChange={onModelChange}
          onBaseUrlChange={onBaseUrlChange}
          onApiKeyChange={onApiKeyChange}
          onStartEditKey={() => {
            setEditingKey(true);
            onApiKeyChange("");
          }}
          onCancelEditKey={() => {
            setEditingKey(false);
            onApiKeyChange("");
          }}
          onClearApiKey={onClearApiKey}
        />

        <AdvancedModelSection
          maxInputTokens={maxInputTokens}
          busy={busy}
          ts={ts}
          onMaxInputTokensChange={onMaxInputTokensChange}
        />

        <div className="flex justify-end pt-1">
          <Button
            type="submit"
            disabled={busy}
            data-testid="model-save-button"
          >
            {saving && (
              <Loader2 className="h-4 w-4 animate-spin" aria-hidden />
            )}
            <span>{saving ? ts("model.saving") : ts("model.save")}</span>
          </Button>
        </div>
      </form>
    </SettingsPageFrame>
  );
}
