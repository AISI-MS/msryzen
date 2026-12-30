"use client";

import React, { useState } from "react";
import { useQueryState } from "nuqs";
import { Folder, Lock } from "lucide-react";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectSeparator,
  SelectTrigger,
} from "@/components/ui/select";
import {
  Tooltip,
  TooltipContent,
  TooltipTrigger,
} from "@/components/ui/tooltip";
import { FolderBrowser } from "@/msryzen/components/FolderBrowser";
import { useWorkspaces } from "@/msryzen/hooks/use-workspaces";
import { useLocale } from "@/msryzen/i18n";

const ADD = "__add_project__";

// Shown below the composer: selects the workspace for a new thread, or displays a locked indicator on an existing thread.
export function ProjectPicker() {
  const { t } = useLocale();
  const [threadId] = useQueryState("threadId");
  const { deploymentUrl, workspaces, workspaceId, setWorkspaceId, addProject } =
    useWorkspaces();
  const [browsing, setBrowsing] = useState(false);
  const current = workspaces?.find((w) => w.id === workspaceId);
  const locked = Boolean(threadId);

  const onChange = (value: string) => {
    if (value === ADD) setBrowsing(true);
    else setWorkspaceId(value);
  };

  const selectNode = (
    <Select
      value={workspaceId ?? ""}
      onValueChange={onChange}
      disabled={locked}
    >
      <SelectTrigger
        className="h-7 w-auto gap-1.5 rounded-full border-none bg-transparent px-2.5 text-xs text-muted-foreground shadow-none transition-colors hover:bg-hover hover:text-foreground disabled:opacity-75"
        title={locked ? undefined : current?.path}
        aria-label={t("project.ariaLabel")}
      >
        <Folder className="h-3.5 w-3.5 shrink-0" />
        <span className="max-w-[260px] truncate">
          {current?.name ?? t("project.placeholder")}
        </span>
        {locked && (
          <Lock
            className="h-3 w-3 shrink-0 opacity-70"
            aria-hidden="true"
          />
        )}
      </SelectTrigger>
      <SelectContent align="start">
        {(workspaces ?? []).map((w) => (
          <SelectItem
            key={w.id}
            value={w.id}
          >
            {w.name}
          </SelectItem>
        ))}
        {(workspaces ?? []).length > 0 && <SelectSeparator />}
        <SelectItem value={ADD}>{t("project.add")}</SelectItem>
      </SelectContent>
    </Select>
  );

  return (
    <>
      {locked ? (
        <Tooltip>
          <TooltipTrigger asChild>
            <span className="inline-flex">{selectNode}</span>
          </TooltipTrigger>
          <TooltipContent side="bottom">
            <p>{t("project.lockedHint")}</p>
            {current?.path && (
              <p className="mt-0.5 font-mono text-[11px] opacity-80">
                {current.path}
              </p>
            )}
          </TooltipContent>
        </Tooltip>
      ) : (
        selectNode
      )}
      {browsing && (
        <FolderBrowser
          deploymentUrl={deploymentUrl}
          onSelect={(path) => {
            setBrowsing(false);
            void addProject(path);
          }}
          onCancel={() => setBrowsing(false)}
        />
      )}
    </>
  );
}
