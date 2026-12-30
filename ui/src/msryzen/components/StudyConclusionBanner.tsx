"use client";

import React from "react";
import { Lightbulb } from "lucide-react";
import { cn } from "@/lib/utils";
import { StudyTrialOutcomes } from "@/msryzen/components/StudyOutcomeRenderers";
import type { StudyTranslator } from "@/msryzen/i18n/study-messages";
import { formatPairedTooltip } from "@/msryzen/lib/study-view-helpers";
import type { StudyRecord, StudyTrial } from "@/msryzen/types";

export type StudyValidationBadgeProps = {
  study: StudyRecord;
  tStudy: StudyTranslator;
};

export function StudyValidationBadge(props: StudyValidationBadgeProps) {
  const { study, tStudy } = props;
  const mode = study.conclusion?.validation_mode;
  if (!mode) return null;
  const tooltip = formatPairedTooltip(study, tStudy);
  let toneClass = "border-line bg-surface text-fg-muted";
  if (mode === "holdout_verified") {
    toneClass =
      "border-teal-600/35 bg-teal-500/12 text-teal-700 dark:border-teal-400/35 dark:text-teal-300";
  } else if (mode === "no_improvement") {
    toneClass = "border-warning/35 bg-warning-soft text-warning";
  }

  return (
    <span
      data-testid="study-validation-badge"
      title={tooltip}
      className={cn(
        "inline-flex shrink-0 items-center rounded-full border px-2 py-0.5 text-[11px] font-medium",
        toneClass
      )}
    >
      {tStudy(`card.validation.${mode}`)}
    </span>
  );
}

export type StudyConclusionBannerProps = {
  study: StudyRecord;
  trial: StudyTrial | null;
  tStudy: StudyTranslator;
};

export function StudyConclusionBanner(props: StudyConclusionBannerProps) {
  const { study, trial, tStudy } = props;
  if (!trial || !trial.change_summary) return null;
  return (
    <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-teal-600/25 bg-teal-500/[0.06] px-2.5 py-1.5 text-xs dark:border-teal-400/25">
      <span className="min-w-0 truncate text-foreground">
        <span className="mr-1.5 font-medium text-teal-700 dark:text-teal-300">
          {tStudy("card.finalChoice")}:
        </span>
        {trial.change_summary}
      </span>
      <StudyTrialOutcomes study={study} trial={trial} tStudy={tStudy} />
    </div>
  );
}

export type StudyExperienceFooterProps = {
  study: StudyRecord;
  tStudy: StudyTranslator;
  onOpenExperienceSettings?: () => void;
};

export function StudyExperienceFooter(props: StudyExperienceFooterProps) {
  const { study, tStudy, onOpenExperienceSettings } = props;
  const rsi = study.conclusion?.rsi_summary;
  const recalled = Math.max(
    rsi?.recalled_count ?? 0,
    study.recalled_exp_ids.length
  );
  const learned = (rsi?.added.length ?? 0) + (rsi?.edited.length ?? 0);
  if (recalled === 0 && learned === 0) return null;

  return (
    <div className="flex items-center justify-between gap-2 border-t border-line/70 pt-2 text-[11px] text-fg-muted">
      <span className="inline-flex min-w-0 items-center gap-1.5">
        <Lightbulb className="h-3.5 w-3.5 shrink-0 text-fg-subtle" aria-hidden />
        <span className="truncate">
          {tStudy("card.experienceFooter", { recalled, learned })}
        </span>
      </span>
      {onOpenExperienceSettings && (
        <button
          type="button"
          data-testid="study-view-experience"
          onClick={onOpenExperienceSettings}
          className="shrink-0 font-medium text-foreground underline-offset-2 hover:underline"
        >
          {tStudy("card.experienceView")}
        </button>
      )}
    </div>
  );
}
