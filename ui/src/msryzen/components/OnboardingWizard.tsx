"use client";

import React, { useCallback, useEffect, useRef, useState } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogTitle,
} from "@/components/ui/dialog";
import { cn } from "@/lib/utils";
import {
  fetchSettings,
  installTool,
  refreshTools,
  updateSettings,
} from "@/msryzen/api/client";
import { FolderBrowser } from "@/msryzen/components/FolderBrowser";
import {
  OnboardingModelStep,
  OnboardingToolsStep,
  OnboardingWorkspaceStep,
} from "@/msryzen/components/OnboardingSteps";
import {
  inferProviderPresetId,
  PROVIDER_PRESETS,
  type ProviderPresetId,
} from "@/msryzen/components/settings/provider-presets";
import { useWorkspaces } from "@/msryzen/hooks/use-workspaces";
import {
  type OnboardingTranslator,
  useOnboardingMessages,
} from "@/msryzen/i18n/onboarding-messages";
import { useSettingsMessages } from "@/msryzen/i18n/settings-messages";
import type {
  PluginProbeStatus,
  SettingsView,
  ToolInstallProgress,
} from "@/msryzen/types";

export const ONBOARDING_DISMISSED_KEY = "msryzen.onboarding.dismissed.v1";

type StepIndex = 0 | 1 | 2;
const STEP_KEYS = ["step.model", "step.workspace", "step.tools"] as const;

const isModelConfigured = (view: SettingsView): boolean => {
  if (!view.model.trim()) return false;
  if (view.has_api_key) return true;
  return inferProviderPresetId(view.base_url ?? "", view.model) === "ollama";
};

const readDismissed = (): boolean => {
  try {
    return window.localStorage.getItem(ONBOARDING_DISMISSED_KEY) === "1";
  } catch {
    return false;
  }
};

const markDismissed = (): void => {
  try {
    window.localStorage.setItem(ONBOARDING_DISMISSED_KEY, "1");
  } catch {
    // Ignore storage quota or private-mode restrictions.
  }
};

type FooterProps = {
  step: StepIndex;
  savingModel: boolean;
  to: OnboardingTranslator;
  onSkip: () => void;
  onBack: () => void;
  onSaveModel: () => void;
  onNextTools: () => void;
  onFinish: () => void;
};

function WizardFooter(props: FooterProps) {
  const {
    step,
    savingModel,
    to,
    onSkip,
    onBack,
    onSaveModel,
    onNextTools,
    onFinish,
  } = props;
  return (
    <div className="flex items-center justify-between gap-2 border-t border-line pt-3">
      <Button
        type="button"
        variant="ghost"
        size="sm"
        data-testid="onboarding-skip"
        onClick={onSkip}
        className="h-8 text-xs text-fg-muted"
      >
        {to("skipAll")}
      </Button>
      <div className="flex items-center gap-2">
        {step > 0 && (
          <Button
            type="button"
            variant="outline"
            size="sm"
            onClick={onBack}
            className="h-8 text-xs"
          >
            {to("back")}
          </Button>
        )}
        {step === 0 && (
          <Button
            type="button"
            variant="default"
            size="sm"
            disabled={savingModel}
            data-testid="onboarding-model-save"
            onClick={onSaveModel}
            className="h-8 text-xs"
          >
            {savingModel ? to("model.saving") : to("model.saveNext")}
          </Button>
        )}
        {step === 1 && (
          <Button
            type="button"
            variant="default"
            size="sm"
            data-testid="onboarding-ws-next"
            onClick={onNextTools}
            className="h-8 text-xs"
          >
            {to("next")}
          </Button>
        )}
        {step === 2 && (
          <Button
            type="button"
            variant="default"
            size="sm"
            data-testid="onboarding-finish"
            onClick={onFinish}
            className="h-8 text-xs"
          >
            {to("finish")}
          </Button>
        )}
      </div>
    </div>
  );
}

export type OnboardingWizardProps = {
  deploymentUrl: string;
  open: boolean;
  onOpenChange: (open: boolean) => void;
  autoCheck?: boolean;
};

const useOnboardingState = (
  deploymentUrl: string,
  open: boolean,
  autoCheck: boolean,
  onOpenChange: (open: boolean) => void
) => {
  const { to } = useOnboardingMessages();
  const { ts } = useSettingsMessages();
  const { workspaces, workspaceId, addProject } = useWorkspaces(deploymentUrl);
  const [step, setStep] = useState<StepIndex>(0);
  const [model, setModel] = useState("");
  const [baseUrl, setBaseUrl] = useState("");
  const [apiKey, setApiKey] = useState("");
  const [hasApiKey, setHasApiKey] = useState(false);
  const [savedLocations, setSavedLocations] = useState<Record<string, string>>({});
  const [tools, setTools] = useState<PluginProbeStatus[]>([]);
  const [savingModel, setSavingModel] = useState(false);
  const [modelError, setModelError] = useState<string | null>(null);
  const [refreshingTools, setRefreshingTools] = useState(false);
  const [installingId, setInstallingId] = useState<string | null>(null);
  const [installProgress, setInstallProgress] = useState<ToolInstallProgress | null>(null);
  const [toolsError, setToolsError] = useState<string | null>(null);
  const checkedAutoRef = useRef(false);
  const skipNextOpenFetchRef = useRef(false);

  const applyView = useCallback((view: SettingsView) => {
    setModel(view.model);
    setBaseUrl(view.base_url ?? "");
    setApiKey("");
    setHasApiKey(view.has_api_key);
    setSavedLocations(view.tool_locations);
    setTools(view.tools);
  }, []);

  useEffect(() => {
    if (!autoCheck || !deploymentUrl || checkedAutoRef.current || workspaces === undefined) return;
    checkedAutoRef.current = true;
    if (readDismissed()) return;
    void fetchSettings(deploymentUrl)
      .then((view) => {
        applyView(view);
        const needModel = !isModelConfigured(view);
        const needWs = workspaces.length === 0 && !workspaceId;
        if (needModel || needWs) {
          setStep(needModel ? 0 : 1);
          skipNextOpenFetchRef.current = true;
          onOpenChange(true);
        }
      })
      .catch(() => undefined);
  }, [autoCheck, deploymentUrl, workspaces, workspaceId, applyView, onOpenChange]);

  useEffect(() => {
    if (!open || !deploymentUrl) return;
    if (skipNextOpenFetchRef.current) {
      skipNextOpenFetchRef.current = false;
      return;
    }
    let active = true;
    void fetchSettings(deploymentUrl)
      .then((view) => {
        if (active) applyView(view);
      })
      .catch(() => undefined);
    return () => {
      active = false;
    };
  }, [open, deploymentUrl, applyView]);

  const handleSaveModelAndNext = async () => {
    const preset = inferProviderPresetId(baseUrl, model);
    const trimmedModel = model.trim();
    if (!trimmedModel || (preset !== "ollama" && !apiKey.trim() && !hasApiKey)) {
      setModelError(to("model.errIncomplete"));
      return;
    }
    setSavingModel(true);
    setModelError(null);
    try {
      const updated = await updateSettings(deploymentUrl, {
        model: trimmedModel,
        base_url: baseUrl.trim() || null,
        ...(apiKey.trim() ? { api_key: apiKey.trim() } : {}),
      });
      applyView(updated);
      toast.success(to("model.saved"));
      setStep(1);
    } catch (err) {
      setModelError(err instanceof Error ? err.message : String(err));
    } finally {
      setSavingModel(false);
    }
  };

  const handleInstallTool = async (pluginId: string) => {
    setInstallingId(pluginId);
    setInstallProgress({ phase: "downloading", downloaded_bytes: 0, total_bytes: null, percent: null });
    setToolsError(null);
    try {
      const nextTools = await installTool(deploymentUrl, pluginId, setInstallProgress);
      setTools(nextTools);
      toast.success(ts("tools.installed", { tool: pluginId }));
    } catch (err) {
      setToolsError(err instanceof Error ? err.message : String(err));
    } finally {
      setInstallingId(null);
      setInstallProgress(null);
    }
  };

  const handleRegisterToolPath = async (pluginId: string, selectedPath: string) => {
    setToolsError(null);
    try {
      const updated = await updateSettings(deploymentUrl, {
        tool_locations: { ...savedLocations, [pluginId]: selectedPath },
      });
      applyView(updated);
      const probed = updated.tools.find((t) => t.plugin_id === pluginId);
      if (probed && probed.status === "missing") {
        const msg = probed.detail || to("tools.pathNotDetected", { tool: pluginId });
        setToolsError(msg);
        toast.warning(msg);
      } else {
        toast.success(to("tools.pathSaved", { tool: pluginId }));
      }
    } catch (err) {
      setToolsError(err instanceof Error ? err.message : String(err));
    }
  };

  const handlePickPreset = (id: ProviderPresetId) => {
    const preset = PROVIDER_PRESETS.find((p) => p.id === id);
    if (!preset) return;
    if (preset.defaultBaseUrl) setBaseUrl(preset.defaultBaseUrl);
    if (!model.trim() && preset.suggestedModels[0]) setModel(preset.suggestedModels[0]);
  };

  const handleRefreshTools = () => {
    setRefreshingTools(true);
    void refreshTools(deploymentUrl).then(setTools).finally(() => setRefreshingTools(false));
  };

  return {
    to, ts, workspaces, addProject, step, setStep, model, setModel, baseUrl, setBaseUrl,
    apiKey, setApiKey, hasApiKey, tools, savingModel, modelError, refreshingTools,
    installingId, installProgress, toolsError, handleSaveModelAndNext, handleInstallTool,
    handleRegisterToolPath, handlePickPreset, handleRefreshTools,
  };
};

export function OnboardingWizard(props: OnboardingWizardProps) {
  const { deploymentUrl, open, onOpenChange, autoCheck = true } = props;
  const s = useOnboardingState(deploymentUrl, open, autoCheck, onOpenChange);
  const [contentEl, setContentEl] = useState<HTMLDivElement | null>(null);
  const [browsingWorkspace, setBrowsingWorkspace] = useState(false);
  const [browsingToolId, setBrowsingToolId] = useState<string | null>(null);

  const finishWizard = () => {
    markDismissed();
    onOpenChange(false);
  };

  return (
    <Dialog open={open} onOpenChange={(next) => { if (!next) markDismissed(); onOpenChange(next); }}>
      <DialogContent
        ref={setContentEl}
        data-testid="onboarding-wizard"
        className="flex h-[min(38rem,calc(100dvh-3rem))] w-[min(42rem,calc(100vw-2rem))] max-w-none flex-col gap-4 overflow-hidden rounded-2xl border border-line bg-card p-6 shadow-float sm:max-w-none"
      >
        <div>
          <DialogTitle className="text-base font-semibold text-foreground">{s.to("title")}</DialogTitle>
          <DialogDescription className="mt-1 text-xs text-fg-muted">{s.to("subtitle")}</DialogDescription>
        </div>
        <div className="flex items-center gap-1.5" role="tablist">
          {STEP_KEYS.map((key, idx) => (
            <button
              key={key}
              type="button"
              role="tab"
              aria-selected={s.step === idx}
              data-testid={`onboarding-step-${idx}`}
              onClick={() => s.setStep(idx as StepIndex)}
              className={cn(
                "flex-1 rounded-lg px-2.5 py-1.5 text-xs font-medium transition-colors",
                s.step === idx ? "bg-selected text-foreground ring-1 ring-line" : "bg-surface-2 text-fg-muted hover:text-foreground"
              )}
            >
              {s.to(key)}
            </button>
          ))}
        </div>
        <div className="min-h-0 flex-1 overflow-y-auto py-1">
          {s.step === 0 && (
            <OnboardingModelStep model={s.model} baseUrl={s.baseUrl} apiKey={s.apiKey} hasApiKey={s.hasApiKey} saving={s.savingModel} error={s.modelError} to={s.to} onBaseUrl={s.setBaseUrl} onModel={s.setModel} onApiKey={s.setApiKey} onPickPreset={s.handlePickPreset} />
          )}
          {s.step === 1 && (
            <OnboardingWorkspaceStep workspaces={s.workspaces ?? []} to={s.to} onAddWorkspace={() => setBrowsingWorkspace(true)} />
          )}
          {s.step === 2 && (
            <OnboardingToolsStep
              tools={s.tools}
              refreshing={s.refreshingTools}
              installingId={s.installingId}
              progress={s.installProgress}
              error={s.toolsError}
              to={s.to}
              ts={s.ts}
              onRefresh={s.handleRefreshTools}
              onInstall={(id) => { void s.handleInstallTool(id); }}
              onBrowse={setBrowsingToolId}
            />
          )}
        </div>
        <WizardFooter
          step={s.step}
          savingModel={s.savingModel}
          to={s.to}
          onSkip={finishWizard}
          onBack={() => s.setStep((s.step - 1) as StepIndex)}
          onSaveModel={() => { void s.handleSaveModelAndNext(); }}
          onNextTools={() => s.setStep(2)}
          onFinish={finishWizard}
        />
        {browsingWorkspace && (
          <FolderBrowser deploymentUrl={deploymentUrl} title={s.to("ws.folderTitle")} container={contentEl} onSelect={(path) => { setBrowsingWorkspace(false); void s.addProject(path).then(() => toast.success(s.to("ws.added"))); }} onCancel={() => setBrowsingWorkspace(false)} />
        )}
        {browsingToolId && (
          <FolderBrowser deploymentUrl={deploymentUrl} title={`${s.to("tools.folderTitle")}: ${browsingToolId}`} container={contentEl} onSelect={(path) => { const tid = browsingToolId; setBrowsingToolId(null); void s.handleRegisterToolPath(tid, path); }} onCancel={() => setBrowsingToolId(null)} />
        )}
      </DialogContent>
    </Dialog>
  );
}
