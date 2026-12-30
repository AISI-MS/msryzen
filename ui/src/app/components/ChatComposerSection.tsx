"use client";

import React, { type FormEvent } from "react";
import { ArrowUp, Square } from "lucide-react";
import { ComposerMetaBar } from "@/app/components/ComposerMetaBar";
import { ToolApprovalInterrupt } from "@/app/components/ToolApprovalInterrupt";
import type { TodoItem } from "@/app/types/types";
import { cn } from "@/lib/utils";
import { ApprovalModePicker } from "@/msryzen/components/ApprovalModePicker";
import {
  GoalRubricBar,
  GoalRubricToggle,
} from "@/msryzen/components/GoalRubricBar";
import { ProjectPicker } from "@/msryzen/components/ProjectPicker";
import { useLocale } from "@/msryzen/i18n";
import { useToolMessages } from "@/msryzen/i18n/tool-messages";
import type {
  HitlResumePayload,
  NormalizedApprovalItem,
} from "@/msryzen/lib/hitl-protocol";
import type { ApprovalMode, RubricStatus } from "@/msryzen/types";

export type ComposerSectionProps = {
  approvalItems: NormalizedApprovalItem[];
  approvalCardKey: string;
  approvalCardRef: React.RefObject<HTMLDivElement | null>;
  textareaRef: React.RefObject<HTMLTextAreaElement | null>;
  todos: TodoItem[];
  isTurnSettled?: boolean;
  threadKey?: string;
  rubric: string;
  rubricStatus: RubricStatus | null;
  rubricIterations: number;
  input: string;
  goalArmed: boolean;
  isLoading: boolean;
  hasPendingApproval: boolean;
  submitDisabled: boolean;
  approvalMode: ApprovalMode;
  approvalLocked: boolean;
  approvalLockReason?: string;
  showProjectPicker?: boolean;
  onInputChange: (val: string) => void;
  onKeyDown: (e: React.KeyboardEvent<HTMLTextAreaElement>) => void;
  onSubmit: (e?: FormEvent) => void;
  onStop: () => void;
  onResume: (val: HitlResumePayload) => void;
  onApprovalModeChange: (mode: ApprovalMode) => void;
  onToggleGoal: () => void;
  onClearGoal: () => void;
};

const getComposerPlaceholder = (params: {
  hasPendingApproval: boolean;
  isLoading: boolean;
  goalArmed: boolean;
  t: ReturnType<typeof useLocale>["t"];
  tt: ReturnType<typeof useToolMessages>["tt"];
}): string => {
  if (params.hasPendingApproval) {
    return params.tt("hitl.composerLockedPlaceholder");
  }
  if (params.isLoading) return params.t("chat.placeholderRunning");
  if (params.goalArmed) return params.t("goal.placeholder");
  return params.t("chat.placeholderIdle");
};

export function ChatComposerSection(props: ComposerSectionProps) {
  const {
    approvalItems,
    approvalCardKey,
    approvalCardRef,
    textareaRef,
    todos,
    isTurnSettled = false,
    threadKey,
    rubric,
    rubricStatus,
    rubricIterations,
    input,
    goalArmed,
    isLoading,
    hasPendingApproval,
    submitDisabled,
    approvalMode,
    approvalLocked,
    approvalLockReason,
    showProjectPicker = true,
    onInputChange,
    onKeyDown,
    onSubmit,
    onStop,
    onResume,
    onApprovalModeChange,
    onToggleGoal,
    onClearGoal,
  } = props;
  const { t } = useLocale();
  const { tt } = useToolMessages();
  const canSend = !submitDisabled && Boolean(input.trim());
  const composerPlaceholder = getComposerPlaceholder({
    hasPendingApproval,
    isLoading,
    goalArmed,
    t,
    tt,
  });

  return (
    <div className="mx-auto w-full max-w-[47.5rem]">
      {hasPendingApproval && (
        <ToolApprovalInterrupt
          key={approvalCardKey}
          items={approvalItems}
          onResume={onResume}
          isLoading={isLoading}
          cardRef={approvalCardRef}
        />
      )}
      <div
        className={cn(
          "flex flex-col overflow-hidden rounded-[28px] border border-line bg-card",
          "shadow-[0_2px_12px_rgba(0,0,0,0.06)] dark:shadow-[0_2px_12px_rgba(0,0,0,0.28)]",
          "transition-shadow duration-150 focus-within:border-line-strong focus-within:shadow-[0_4px_20px_rgba(0,0,0,0.10)] dark:focus-within:shadow-[0_4px_20px_rgba(0,0,0,0.40)]",
          goalArmed && "border-foreground/30",
          hasPendingApproval && "opacity-75"
        )}
      >
        <ComposerMetaBar
          todos={todos}
          isTurnSettled={isTurnSettled}
          threadKey={threadKey}
        />
        <GoalRubricBar
          activeRubric={rubric}
          status={rubricStatus}
          iterations={rubricIterations}
          disabled={isLoading || hasPendingApproval}
          onClear={onClearGoal}
        />
        <form onSubmit={onSubmit} className="flex flex-col">
          <textarea
            ref={textareaRef}
            value={input}
            onChange={(e) => onInputChange(e.target.value)}
            onKeyDown={onKeyDown}
            disabled={hasPendingApproval}
            placeholder={composerPlaceholder}
            className="font-inherit field-sizing-content max-h-52 min-h-[3rem] w-full resize-none border-0 bg-transparent px-5 pb-2 pt-3.5 text-[15px] leading-6 text-foreground outline-none placeholder:text-fg-subtle disabled:cursor-not-allowed"
            rows={1}
          />
          <div className="flex items-center justify-between gap-2 px-3 pb-3 pt-1">
            <div className="flex flex-wrap items-center gap-1.5">
              <ApprovalModePicker
                mode={approvalMode}
                onChange={onApprovalModeChange}
                locked={approvalLocked}
                lockReason={approvalLockReason}
              />
              <GoalRubricToggle
                active={goalArmed}
                disabled={isLoading || hasPendingApproval}
                onToggle={onToggleGoal}
              />
            </div>
            <button
              type={isLoading ? "button" : "submit"}
              onClick={isLoading ? onStop : undefined}
              disabled={!isLoading && !canSend}
              aria-label={isLoading ? t("chat.stop") : t("chat.send")}
              title={isLoading ? t("chat.stop") : t("chat.send")}
              className="flex size-9 shrink-0 items-center justify-center rounded-full bg-primary text-primary-foreground transition-colors hover:bg-primary-hover focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2 disabled:cursor-not-allowed disabled:opacity-40"
            >
              {isLoading ? (
                <Square className="h-3.5 w-3.5 fill-current" aria-hidden="true" />
              ) : (
                <ArrowUp className="h-4 w-4" aria-hidden="true" />
              )}
            </button>
          </div>
        </form>
      </div>
      {showProjectPicker && (
        <div className="mt-2 flex items-center px-2">
          <ProjectPicker />
        </div>
      )}
    </div>
  );
}
