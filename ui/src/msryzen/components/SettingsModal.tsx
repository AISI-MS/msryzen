"use client";

import React, { useEffect, useRef, useState } from "react";
import {
  Compass,
  Cpu,
  Lightbulb,
  Loader2,
  Palette,
  Plug,
  UserCog,
  Wrench,
} from "lucide-react";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogTitle,
} from "@/components/ui/dialog";
import { cn } from "@/lib/utils";
import { FolderBrowser } from "@/msryzen/components/FolderBrowser";
import { AppearanceSettingsTab } from "@/msryzen/components/settings/AppearanceSettingsTab";
import { ExtensionsSettingsTab } from "@/msryzen/components/settings/ExtensionsSettingsTab";
import { LearnedExperienceTab } from "@/msryzen/components/settings/LearnedExperienceTab";
import { ModelSettingsTab } from "@/msryzen/components/settings/ModelSettingsTab";
import { PreferencesMemoryTab } from "@/msryzen/components/settings/PreferencesMemoryTab";
import { ToolLocationsTab } from "@/msryzen/components/settings/ToolLocationsTab";
import { useSettingsSections } from "@/msryzen/components/settings/use-settings-sections";
import {
  type SettingsMessageKey,
  useSettingsMessages,
} from "@/msryzen/i18n/settings-messages";

export type SettingsSectionId =
  | "model"
  | "tools"
  | "extensions"
  | "preferences"
  | "experience"
  | "appearance";

export type SettingsModalProps = {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  deploymentUrl: string;
  initialSection?: SettingsSectionId;
  onOpenOnboarding?: () => void;
};

type SectionId = SettingsSectionId;

type NavItem = {
  id: SectionId;
  labelKey: SettingsMessageKey;
  icon: React.ComponentType<{ className?: string; strokeWidth?: number }>;
};

const NAV_ITEMS: readonly NavItem[] = [
  { id: "model", labelKey: "shell.nav.model", icon: Cpu },
  { id: "tools", labelKey: "shell.nav.tools", icon: Wrench },
  { id: "extensions", labelKey: "shell.nav.extensions", icon: Plug },
  { id: "preferences", labelKey: "shell.nav.preferences", icon: UserCog },
  { id: "experience", labelKey: "shell.nav.experience", icon: Lightbulb },
  { id: "appearance", labelKey: "shell.nav.appearance", icon: Palette },
];

type SectionPaneProps = {
  section: SectionId;
  deploymentUrl: string;
  state: ReturnType<typeof useSettingsSections>;
  portalContainer: HTMLElement | null;
  onPickFolder: (pluginId: string) => void;
};

function SectionPane(props: SectionPaneProps) {
  const { section, deploymentUrl, state, portalContainer, onPickFolder } =
    props;
  const { ts } = useSettingsMessages();

  if (section === "appearance") {
    return <AppearanceSettingsTab />;
  }

  if (section === "extensions") {
    return (
      <ExtensionsSettingsTab
        deploymentUrl={deploymentUrl}
        portalContainer={portalContainer}
      />
    );
  }

  if (section === "preferences") {
    return <PreferencesMemoryTab deploymentUrl={deploymentUrl} />;
  }

  if (section === "experience") {
    return (
      <LearnedExperienceTab
        deploymentUrl={deploymentUrl}
        portalContainer={portalContainer}
      />
    );
  }

  if (state.loading) {
    return (
      <div className="flex flex-1 items-center justify-center gap-2 py-16 text-sm text-fg-muted">
        <Loader2 className="h-4 w-4 animate-spin" aria-hidden />
        <span>{ts("shell.loading")}</span>
      </div>
    );
  }

  if (section === "model") {
    return (
      <ModelSettingsTab
        loadRevision={state.loadRevision}
        model={state.model}
        baseUrl={state.baseUrl}
        apiKey={state.apiKey}
        hasApiKey={state.hasApiKey}
        apiKeyMasked={state.apiKeyMasked}
        maxInputTokens={state.maxInputTokens}
        saving={state.savingModel}
        clearingKey={state.clearingKey}
        errorMessage={state.modelError}
        onModelChange={state.setModel}
        onBaseUrlChange={state.setBaseUrl}
        onApiKeyChange={state.setApiKey}
        onMaxInputTokensChange={state.setMaxInputTokens}
        onSave={() => {
          void state.handleSaveModel();
        }}
        onClearApiKey={() => {
          void state.handleClearApiKey();
        }}
      />
    );
  }

  return (
    <ToolLocationsTab
      tools={state.tools}
      savedLocations={state.savedLocations}
      draftLocations={state.draftLocations}
      refreshing={state.refreshingTools}
      savingPluginId={state.savingPluginId}
      installingPluginId={state.installingPluginId}
      installProgress={state.installProgress}
      deletingPluginId={state.deletingPluginId}
      errorMessage={state.toolsError}
      portalContainer={portalContainer}
      onRefresh={() => {
        void state.handleRefreshTools();
      }}
      onInstallTool={(pluginId) => {
        void state.handleInstallTool(pluginId);
      }}
      onDraftChange={state.handleDraftPathChange}
      onPickFolder={onPickFolder}
      onSavePath={state.handleSaveToolPath}
      onClearLocation={state.handleClearToolPath}
      onDeleteUserPlugin={(pluginId) => {
        void state.handleDeleteUserPlugin(pluginId);
      }}
    />
  );
}

export function SettingsModal(props: SettingsModalProps) {
  const { open, onOpenChange, deploymentUrl, initialSection, onOpenOnboarding } = props;
  const { ts } = useSettingsMessages();
  const [section, setSection] = useState<SectionId>(initialSection ?? "model");
  const [contentEl, setContentEl] = useState<HTMLDivElement | null>(null);
  const [pickingPluginId, setPickingPluginId] = useState<string | null>(null);
  const state = useSettingsSections(open, deploymentUrl);
  const prevOpenRef = useRef(false);

  // Reset to initialSection (or default "model") every time the dialog opens so
  // deep-linking to "experience" never sticks across subsequent opens.
  useEffect(() => {
    const wasOpen = prevOpenRef.current;
    prevOpenRef.current = open;
    if (open && !wasOpen) {
      setSection(initialSection ?? "model");
    } else if (open && initialSection) {
      setSection(initialSection);
    }
  }, [open, initialSection]);

  const handleOpenChange = (nextOpen: boolean) => {
    if (!nextOpen) {
      setPickingPluginId(null);
    }
    onOpenChange(nextOpen);
  };

  const handleSelectFolder = (selectedPath: string) => {
    if (!pickingPluginId) return;
    state.handleDraftPathChange(pickingPluginId, selectedPath);
    setPickingPluginId(null);
  };

  const activeInitialPath = pickingPluginId
    ? state.draftLocations[pickingPluginId] ??
      state.savedLocations[pickingPluginId] ??
      null
    : null;

  return (
    <Dialog
      open={open}
      onOpenChange={handleOpenChange}
    >
      <DialogContent
        ref={setContentEl}
        onEscapeKeyDown={(event) => {
          if (pickingPluginId) {
            event.preventDefault();
            setPickingPluginId(null);
          }
        }}
        className="flex h-[min(44rem,calc(100dvh-4rem))] w-[min(76rem,calc(100vw-2rem))] max-w-none flex-col gap-0 overflow-hidden rounded-2xl border border-line bg-card p-0 shadow-float sm:max-w-none sm:flex-row"
      >
        <aside className="flex shrink-0 flex-col border-b border-line bg-surface-2 sm:w-[13.75rem] sm:border-b-0 sm:border-r">
          <div className="px-4 pb-1 pt-4 sm:pb-2">
            <DialogTitle className="text-base font-semibold leading-none text-foreground">
              {ts("shell.title")}
            </DialogTitle>
            <DialogDescription className="sr-only">
              {ts("shell.description")}
            </DialogDescription>
          </div>
          <nav
            aria-label={ts("shell.navAria")}
            className="flex flex-row gap-1 overflow-x-auto p-2.5 sm:flex-col sm:overflow-x-visible sm:p-3 sm:pt-2"
          >
            {NAV_ITEMS.map((item) => {
              const active = section === item.id;
              return (
                <button
                  key={item.id}
                  type="button"
                  data-testid={`settings-nav-${item.id}`}
                  aria-current={active ? "page" : undefined}
                  onClick={() => setSection(item.id)}
                  className={cn(
                    "flex items-center gap-2.5 rounded-lg px-3 py-2 text-left text-sm whitespace-nowrap transition-colors outline-none hover:bg-hover focus-visible:ring-2 focus-visible:ring-ring",
                    active
                      ? "bg-selected font-medium text-foreground"
                      : "text-muted-foreground hover:text-foreground"
                  )}
                >
                  <item.icon
                    className="h-[18px] w-[18px] shrink-0"
                    strokeWidth={1.6}
                    aria-hidden
                  />
                  <span>{ts(item.labelKey)}</span>
                </button>
              );
            })}
          </nav>
          {onOpenOnboarding && (
            <div className="mt-auto hidden border-t border-line p-3 sm:block">
              <button
                type="button"
                data-testid="settings-open-onboarding"
                onClick={() => {
                  onOpenChange(false);
                  onOpenOnboarding();
                }}
                className="flex w-full items-center gap-2 rounded-lg px-3 py-2 text-left text-xs text-muted-foreground transition-colors hover:bg-hover hover:text-foreground"
              >
                <Compass className="h-4 w-4 shrink-0" strokeWidth={1.6} aria-hidden />
                <span>{ts("shell.openGuide")}</span>
              </button>
            </div>
          )}
        </aside>

        <div className="flex min-h-0 min-w-0 flex-1 flex-col overflow-y-auto p-6">
          {state.loadError &&
            section !== "appearance" &&
            section !== "extensions" &&
            section !== "experience" && (
              <p
                role="alert"
                className="mb-4 rounded-xl border border-danger/30 bg-danger-soft px-4 py-2.5 text-xs text-danger"
              >
                {state.loadError}
              </p>
            )}
          <SectionPane
            section={section}
            deploymentUrl={deploymentUrl}
            state={state}
            portalContainer={contentEl}
            onPickFolder={setPickingPluginId}
          />
        </div>

        {pickingPluginId && (
          <FolderBrowser
            deploymentUrl={deploymentUrl}
            title={`${ts("tools.folderTitle")}: ${pickingPluginId}`}
            initialPath={activeInitialPath}
            container={contentEl}
            onSelect={handleSelectFolder}
            onCancel={() => setPickingPluginId(null)}
          />
        )}
      </DialogContent>
    </Dialog>
  );
}
