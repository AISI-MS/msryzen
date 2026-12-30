"use client";

import React, { useEffect, useMemo, useState } from "react";
import {
  ChevronDown,
  ChevronRight,
  Copy,
  FolderOpen,
  RefreshCw,
  Trash2,
} from "lucide-react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import type { ExtensionsTranslator } from "@/msryzen/i18n/extensions-messages";
import { getDesktopBridge } from "@/msryzen/lib/desktop-bridge";
import {
  extractUserSkillDirName,
  isDeletableUserSkillDirName,
} from "@/msryzen/lib/mcp-json-import";
import type { ExtensionSkillView } from "@/msryzen/types";
import { SettingsGroup, StatusPill } from "./SettingsPrimitives";

export type UserSkillsSectionProps = {
  userSkillsDir: string;
  skills: ExtensionSkillView[];
  refreshing: boolean;
  deletingSkillName: string | null;
  te: ExtensionsTranslator;
  onRefresh: () => void;
  onRequestDeleteSkill: (dirName: string, displayName: string) => void;
};

const copyWithFallback = (text: string): boolean => {
  if (typeof document === "undefined") return false;
  const textarea = document.createElement("textarea");
  textarea.value = text;
  textarea.setAttribute("readonly", "");
  textarea.style.position = "fixed";
  textarea.style.top = "-9999px";
  textarea.style.opacity = "0";
  document.body.appendChild(textarea);
  try {
    textarea.select();
    textarea.setSelectionRange(0, text.length);
    return document.execCommand("copy");
  } finally {
    document.body.removeChild(textarea);
  }
};

const copyTextToClipboard = async (text: string): Promise<void> => {
  if (typeof navigator !== "undefined" && navigator.clipboard?.writeText) {
    try {
      await navigator.clipboard.writeText(text);
      return;
    } catch (err) {
      if (copyWithFallback(text)) return;
      throw err;
    }
  }
  if (!copyWithFallback(text)) {
    throw new Error("Clipboard unavailable");
  }
};

type SkillRowProps = {
  skill: ExtensionSkillView;
  deleteDirName: string | null;
  deleting: boolean;
  te: ExtensionsTranslator;
  onRequestDelete?: () => void;
};

function SkillListRow(props: SkillRowProps) {
  const { skill, deleteDirName, deleting, te, onRequestDelete } = props;
  const isInvalid = skill.status === "invalid";

  return (
    <div
      data-testid={`extension-skill-row-${skill.source}-${skill.name}`}
      className="flex items-start justify-between gap-3 px-4 py-3"
    >
      <div className="min-w-0 flex-1">
        <div className="flex flex-wrap items-center gap-2">
          <span className="text-[13px] font-medium text-foreground">
            {skill.name}
          </span>
          <StatusPill
            status={skill.status}
            tone={isInvalid ? "error" : "ok"}
            label={te(isInvalid ? "skills.status.invalid" : "skills.status.ready")}
          />
        </div>
        {skill.description && (
          <p className="mt-1 text-xs leading-relaxed text-fg-muted">
            {skill.description}
          </p>
        )}
        {isInvalid && skill.error && (
          <p className="mt-1 rounded-md border border-danger/30 bg-danger-soft px-2.5 py-1.5 font-mono text-[11px] text-danger">
            {skill.error}
          </p>
        )}
      </div>

      {deleteDirName && onRequestDelete && (
        <Button
          type="button"
          variant="ghost"
          size="icon"
          disabled={deleting}
          data-testid={`skill-delete-${deleteDirName}`}
          aria-label={te("skills.delete")}
          title={te("skills.delete")}
          onClick={onRequestDelete}
          className="h-8 w-8 shrink-0 text-destructive hover:text-destructive"
        >
          <Trash2 className="h-3.5 w-3.5" aria-hidden />
        </Button>
      )}
    </div>
  );
}

type CollapsibleSkillGroupProps = {
  title: string;
  skills: ExtensionSkillView[];
  defaultOpen: boolean;
  emptyText: string;
  readOnly?: boolean;
  canDelete?: boolean;
  deletingSkillName?: string | null;
  te: ExtensionsTranslator;
  onRequestDeleteSkill?: (dirName: string, displayName: string) => void;
};

function SkillCategorySection(props: CollapsibleSkillGroupProps) {
  const {
    title,
    skills,
    defaultOpen,
    emptyText,
    readOnly,
    canDelete,
    deletingSkillName,
    te,
    onRequestDeleteSkill,
  } = props;
  const [open, setOpen] = useState(defaultOpen);

  return (
    <div className="flex flex-col">
      <button
        type="button"
        aria-expanded={open}
        onClick={() => setOpen((prev) => !prev)}
        className="flex items-center justify-between gap-2 bg-surface-2/70 px-4 py-2 text-left transition-colors hover:bg-hover/60"
      >
        <span className="inline-flex items-center gap-1.5 text-xs font-medium text-foreground">
          {open ? (
            <ChevronDown className="h-3.5 w-3.5 text-fg-muted" aria-hidden />
          ) : (
            <ChevronRight className="h-3.5 w-3.5 text-fg-muted" aria-hidden />
          )}
          <span>{title}</span>
          <span className="rounded-full bg-muted px-1.5 py-0.5 text-[11px] tabular-nums text-fg-muted">
            {skills.length}
          </span>
        </span>
        {readOnly && (
          <span className="text-[11px] text-fg-subtle">
            {te("skills.readOnlyBadge")}
          </span>
        )}
      </button>

      {open &&
        (skills.length === 0 ? (
          <div className="px-4 py-4 text-xs text-fg-subtle">{emptyText}</div>
        ) : (
          <div className="divide-y divide-line">
            {skills.map((skill) => {
              const dirName = extractUserSkillDirName(skill.path);
              const validDir =
                Boolean(canDelete) &&
                skill.source === "user_skill" &&
                isDeletableUserSkillDirName(dirName)
                  ? dirName
                  : null;
              return (
                <SkillListRow
                  key={`${skill.source}:${skill.path}`}
                  skill={skill}
                  deleteDirName={validDir}
                  deleting={validDir !== null && deletingSkillName === validDir}
                  te={te}
                  onRequestDelete={
                    validDir && onRequestDeleteSkill
                      ? () => onRequestDeleteSkill(validDir, skill.name)
                      : undefined
                  }
                />
              );
            })}
          </div>
        ))}
    </div>
  );
}

export function UserSkillsSection(props: UserSkillsSectionProps) {
  const {
    userSkillsDir,
    skills,
    refreshing,
    deletingSkillName,
    te,
    onRefresh,
    onRequestDeleteSkill,
  } = props;
  const [isDesktop, setIsDesktop] = useState(false);

  useEffect(() => {
    setIsDesktop(Boolean(getDesktopBridge()?.isDesktop));
  }, []);

  const grouped = useMemo(() => {
    const user: ExtensionSkillView[] = [];
    const plugin: ExtensionSkillView[] = [];
    const builtin: ExtensionSkillView[] = [];
    for (const item of skills) {
      if (item.source === "user_skill") user.push(item);
      else if (item.source === "user_plugin" || item.source === "plugin") {
        plugin.push(item);
      } else {
        builtin.push(item);
      }
    }
    return { user, plugin, builtin };
  }, [skills]);

  const handleOpenOrCopyDir = async () => {
    if (!userSkillsDir) return;
    const bridge = getDesktopBridge();
    if (bridge?.isDesktop) {
      try {
        await bridge.showInFolder(userSkillsDir);
      } catch (err) {
        const msg = err instanceof Error ? err.message : String(err);
        toast.error(te("skills.openFailed", { error: msg }));
      }
      return;
    }
    try {
      await copyTextToClipboard(userSkillsDir);
      toast.success(te("skills.pathCopied"));
    } catch (err) {
      const msg = err instanceof Error ? err.message : String(err);
      toast.error(te("skills.copyFailed", { error: msg }));
    }
  };

  return (
    <SettingsGroup
      title={te("skills.groupTitle")}
      hint={te("skills.groupHint")}
    >
      <div className="flex flex-wrap items-center justify-between gap-2 px-4 py-3">
        <div
          className="min-w-0 flex-1 truncate font-mono text-xs text-fg-subtle"
          title={userSkillsDir}
        >
          {userSkillsDir}
        </div>
        <div className="flex items-center gap-2">
          <Button
            type="button"
            variant="outline"
            size="sm"
            disabled={!userSkillsDir}
            data-testid="open-skills-folder-button"
            title={userSkillsDir}
            onClick={() => {
              void handleOpenOrCopyDir();
            }}
            className="h-8 px-2.5 text-xs"
          >
            {isDesktop ? (
              <FolderOpen className="h-3.5 w-3.5" aria-hidden />
            ) : (
              <Copy className="h-3.5 w-3.5" aria-hidden />
            )}
            <span>
              {isDesktop ? te("skills.openFolder") : te("skills.copyPath")}
            </span>
          </Button>
          <Button
            type="button"
            variant="outline"
            size="sm"
            disabled={refreshing}
            data-testid="refresh-skills-button"
            onClick={onRefresh}
            className="h-8 px-2.5 text-xs"
          >
            <RefreshCw
              className={`h-3.5 w-3.5 ${refreshing ? "animate-spin" : ""}`}
              aria-hidden
            />
            <span>
              {refreshing ? te("skills.refreshing") : te("skills.refresh")}
            </span>
          </Button>
        </div>
      </div>

      <SkillCategorySection
        title={te("skills.section.user")}
        skills={grouped.user}
        defaultOpen={true}
        emptyText={te("skills.emptyUser")}
        canDelete={true}
        deletingSkillName={deletingSkillName}
        te={te}
        onRequestDeleteSkill={onRequestDeleteSkill}
      />
      <SkillCategorySection
        title={te("skills.section.plugin")}
        skills={grouped.plugin}
        defaultOpen={false}
        emptyText={te("skills.emptyGroup")}
        readOnly={true}
        te={te}
      />
      <SkillCategorySection
        title={te("skills.section.builtin")}
        skills={grouped.builtin}
        defaultOpen={false}
        emptyText={te("skills.emptyGroup")}
        readOnly={true}
        te={te}
      />
    </SettingsGroup>
  );
}
