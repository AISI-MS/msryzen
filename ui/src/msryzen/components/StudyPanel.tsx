"use client";

import React, { useMemo, useState } from "react";
import {
  CheckCircle2,
  ChevronDown,
  ChevronRight,
  Shield,
  Square,
} from "lucide-react";
import { Button } from "@/components/ui/button";
import {
  StudyExperienceFooter,
  StudyValidationBadge,
} from "@/msryzen/components/StudyConclusionBanner";
import { StudyHeaderSummary } from "@/msryzen/components/StudyOutcomeRenderers";
import { StudyTrendChart } from "@/msryzen/components/StudyTrendChart";
import {
  type StudyTrialFilter,
  StudyTrialList,
} from "@/msryzen/components/StudyTrialList";
import { isStudyPhaseRunning } from "@/msryzen/hooks/use-thread-study";
import {
  type StudyTranslator,
  useStudyMessages,
} from "@/msryzen/i18n/study-messages";
import {
  collectConstraintLines,
  findActiveTrial,
  isStudyNoImprovement,
  isTrialSkipped,
} from "@/msryzen/lib/study-view-helpers";
import type { StudyRecord, StudyTrial } from "@/msryzen/types";

export type StudyPanelProps = {
  studies?: StudyRecord[];
  study: StudyRecord | null;
  isCancelling?: boolean;
  onSelectStudy?: (studyId: string) => void;
  onCancel?: () => void;
  onLocateRun?: (runId: string) => void;
  onOpenExperienceSettings?: () => void;
};

const formatStudyOptionLabel = (
  item: StudyRecord,
  tStudy: StudyTranslator
): string => {
  const shortId = item.study_id.slice(-4);
  const tools = item.tools.length > 0 ? item.tools.join(", ") : shortId;
  let phaseLabel = tStudy("panel.phaseRunning");
  if (item.phase === "done") {
    phaseLabel = tStudy("card.done");
  } else if (item.phase === "cancelled") {
    phaseLabel = tStudy("card.cancelled");
  }
  const trialsText = tStudy("panel.switcherTrials", {
    count: item.trials.length,
  });
  return `${tools} · ${phaseLabel} · ${trialsText} (#${shortId})`;
};

function StudySwitcherBar(props: {
  studies: StudyRecord[];
  activeStudyId: string;
  tStudy: StudyTranslator;
  onSelectStudy: (studyId: string) => void;
}) {
  const { studies, activeStudyId, tStudy, onSelectStudy } = props;
  if (studies.length < 2) return null;
  const activeIdx = Math.max(
    0,
    studies.findIndex((item) => item.study_id === activeStudyId)
  );

  return (
    <div
      data-testid="study-switcher"
      className="flex items-center gap-2 border-b border-line bg-surface/60 px-4 py-2 text-xs"
    >
      <span className="shrink-0 text-[11px] font-medium text-fg-subtle">
        {tStudy("panel.switcherLabel")}
      </span>
      <select
        data-testid="study-switcher-select"
        aria-label={tStudy("panel.switcherLabel")}
        value={activeStudyId}
        onChange={(e) => onSelectStudy(e.target.value)}
        className="min-w-0 flex-1 truncate rounded-md border border-line bg-card px-2 py-1 text-xs font-medium text-foreground transition-colors hover:border-line-strong focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
      >
        {studies.map((item) => (
          <option key={item.study_id} value={item.study_id}>
            {formatStudyOptionLabel(item, tStudy)}
          </option>
        ))}
      </select>
      <span className="shrink-0 font-mono text-[11px] tabular-nums text-fg-subtle">
        {tStudy("panel.switcherCount", {
          index: activeIdx + 1,
          total: studies.length,
        })}
      </span>
    </div>
  );
}

type PanelHeaderProps = {
  study: StudyRecord;
  running: boolean;
  isCancelling: boolean;
  tStudy: StudyTranslator;
  onCancel?: () => void;
};

function PanelHeader(props: PanelHeaderProps) {
  const { study, running, isCancelling, tStudy, onCancel } = props;
  const progressLabel =
    study.budget_trials > 0
      ? tStudy("card.exploring", {
          current: Math.min(study.trials.length, study.budget_trials),
          total: study.budget_trials,
        })
      : tStudy("card.exploringOpen", { current: study.trials.length });

  return (
    <div className="flex flex-col gap-2 border-b border-line px-4 py-3">
      <div className="flex items-center justify-between gap-2">
        <div className="flex min-w-0 items-center gap-1.5 text-xs font-semibold text-foreground">
          {running ? (
            <>
              <span
                className="h-2 w-2 shrink-0 rounded-full bg-teal-600 animate-pulse dark:bg-teal-400"
                aria-hidden
              />
              <span className="truncate">{progressLabel}</span>
            </>
          ) : (
            <>
              {study.phase === "done" ? (
                <CheckCircle2
                  className="h-3.5 w-3.5 shrink-0 text-teal-600 dark:text-teal-400"
                  aria-hidden
                />
              ) : (
                <Square className="h-3 w-3 shrink-0 text-fg-muted" aria-hidden />
              )}
              <span className="truncate">
                {study.phase === "done"
                  ? tStudy("card.done")
                  : tStudy("card.cancelled")}
              </span>
            </>
          )}
        </div>

        <div className="flex shrink-0 items-center gap-1.5">
          {!running && <StudyValidationBadge study={study} tStudy={tStudy} />}
          {running && onCancel && (
            <Button
              type="button"
              variant="outline"
              size="sm"
              data-testid="study-cancel-button"
              disabled={isCancelling}
              onClick={onCancel}
              className="h-6 px-2 text-xs"
            >
              {isCancelling ? tStudy("card.stopping") : tStudy("card.stop")}
            </Button>
          )}
        </div>
      </div>

      {study.goal && (
        <p
          className="line-clamp-3 text-xs leading-relaxed text-fg-muted"
          title={study.goal}
        >
          {study.goal}
        </p>
      )}

      <div className="flex flex-wrap items-center justify-between gap-2">
        <StudyHeaderSummary study={study} tStudy={tStudy} />
        {study.conclusion?.paired_summary && (
          <span className="font-mono text-[11px] tabular-nums text-fg-subtle">
            {study.conclusion.paired_summary}
          </span>
        )}
      </div>
    </div>
  );
}

type ConstraintsSectionProps = {
  study: StudyRecord;
  constraintLines: readonly string[];
  tStudy: StudyTranslator;
};

function ConstraintsSection(props: ConstraintsSectionProps) {
  const { study, constraintLines, tStudy } = props;
  const [open, setOpen] = useState(false);
  const trainCount = study.split.train.length;
  const holdoutCount = study.split.holdout.length;
  const hasAny =
    constraintLines.length > 0 ||
    trainCount > 0 ||
    holdoutCount > 0 ||
    study.tools.length > 0;
  if (!hasAny) return null;

  const summaryBits: string[] = [];
  if (constraintLines.length > 0) {
    summaryBits.push(
      tStudy("card.constraintsBadge", { count: constraintLines.length })
    );
  }
  if (trainCount > 0 || holdoutCount > 0) {
    summaryBits.push(
      `${tStudy("panel.trainSplit")} ${trainCount} / ${tStudy("panel.holdoutSplit")} ${holdoutCount}`
    );
  }

  return (
    <div className="border-b border-line px-4 py-2">
      <button
        type="button"
        onClick={() => setOpen((prev) => !prev)}
        aria-expanded={open}
        className="flex w-full items-center justify-between gap-2 rounded-md py-0.5 text-left text-[11px] text-fg-muted transition-colors hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
      >
        <span className="inline-flex min-w-0 items-center gap-1.5">
          <Shield className="h-3 w-3 shrink-0" aria-hidden />
          <span className="truncate font-medium">
            {tStudy("panel.constraintsTitle")}
          </span>
          {summaryBits.length > 0 && (
            <span className="truncate text-fg-subtle">
              · {summaryBits.join(" · ")}
            </span>
          )}
        </span>
        {open ? (
          <ChevronDown className="h-3.5 w-3.5 shrink-0" aria-hidden />
        ) : (
          <ChevronRight className="h-3.5 w-3.5 shrink-0" aria-hidden />
        )}
      </button>

      {open && (
        <div className="mt-2 flex flex-col gap-1.5 pl-4 text-[11px] text-fg-muted">
          {study.tools.length > 0 && (
            <div className="flex gap-2">
              <span className="shrink-0 text-fg-subtle">
                {tStudy("panel.toolsLabel")}:
              </span>
              <span className="font-mono text-foreground">
                {study.tools.join(", ")}
              </span>
            </div>
          )}
          {constraintLines.map((line) => (
            <div key={line} className="break-all font-mono text-foreground/85">
              {line}
            </div>
          ))}
          {trainCount > 0 && (
            <div className="break-all text-fg-subtle">
              {tStudy("panel.trainSplit")}: {study.split.train.join(", ")}
            </div>
          )}
          {holdoutCount > 0 && (
            <div className="break-all text-fg-subtle">
              {tStudy("panel.holdoutSplit")}: {study.split.holdout.join(", ")}
            </div>
          )}
        </div>
      )}
    </div>
  );
}

function ActiveTrialBanner(props: {
  running: boolean;
  activeTrial: StudyTrial | null;
  tStudy: StudyTranslator;
}) {
  const { running, activeTrial, tStudy } = props;
  if (!running || !activeTrial?.change_summary) return null;
  const text = activeTrial.hypothesis
    ? tStudy("card.tryingWithReason", {
        index: activeTrial.trial_index,
        change: activeTrial.change_summary,
        reason: activeTrial.hypothesis,
      })
    : tStudy("card.trying", {
        index: activeTrial.trial_index,
        change: activeTrial.change_summary,
      });
  return (
    <div className="border-b border-line bg-surface/60 px-4 py-2 text-xs text-fg-muted">
      {text}
    </div>
  );
}

export function StudyPanel(props: StudyPanelProps) {
  const {
    studies = [],
    study,
    isCancelling = false,
    onSelectStudy,
    onCancel,
    onLocateRun,
    onOpenExperienceSettings,
  } = props;
  const { tStudy } = useStudyMessages();
  const [selectedTrialId, setSelectedTrialId] = useState<string | null>(null);
  const [filter, setFilter] = useState<StudyTrialFilter>("all");

  const running = study ? isStudyPhaseRunning(study.phase) : false;
  const constraintLines = useMemo(
    () => (study ? collectConstraintLines(study, tStudy) : []),
    [study, tStudy]
  );
  const bestIds = useMemo(
    () => new Set(study?.conclusion?.best_trial_ids ?? []),
    [study]
  );
  const noImprovement = study ? isStudyNoImprovement(study) : false;
  const activeTrial = study && running ? findActiveTrial(study) : null;

  const { orderedTrials, issueCount } = useMemo(() => {
    if (!study) return { orderedTrials: [] as StudyTrial[], issueCount: 0 };
    const sorted = [...study.trials].sort((a, b) => b.trial_index - a.trial_index);
    const issues = sorted.filter((t) => isTrialSkipped(t, study.outcome_kind)).length;
    return { orderedTrials: sorted, issueCount: issues };
  }, [study]);

  const filteredTrials = useMemo(() => {
    if (!study || filter === "all") return orderedTrials;
    if (filter === "issues") {
      return orderedTrials.filter((t) => isTrialSkipped(t, study.outcome_kind));
    }
    return orderedTrials.filter((t) => !isTrialSkipped(t, study.outcome_kind));
  }, [study, orderedTrials, filter]);

  if (!study) {
    return (
      <div
        data-testid="study-panel-empty"
        className="flex h-full items-center justify-center p-6 text-center text-xs text-fg-muted"
      >
        {tStudy("panel.empty")}
      </div>
    );
  }

  return (
    <div
      data-testid="study-panel"
      className="flex h-full min-h-0 flex-col bg-background"
    >
      {studies.length >= 2 && onSelectStudy && (
        <StudySwitcherBar
          studies={studies}
          activeStudyId={study.study_id}
          tStudy={tStudy}
          onSelectStudy={onSelectStudy}
        />
      )}
      <PanelHeader
        study={study}
        running={running}
        isCancelling={isCancelling}
        tStudy={tStudy}
        onCancel={onCancel}
      />

      <ConstraintsSection
        study={study}
        constraintLines={constraintLines}
        tStudy={tStudy}
      />

      <div className="min-h-0 flex-1 overflow-y-auto overscroll-contain">
        {study.trials.length > 0 && (
          <div className="border-b border-line px-4 py-3">
            <StudyTrendChart
              study={study}
              selectedTrialId={selectedTrialId}
              tStudy={tStudy}
              onSelectTrial={(trialId) => {
                setFilter("all");
                setSelectedTrialId(trialId);
              }}
              onLocateRun={onLocateRun}
            />
          </div>
        )}

        <ActiveTrialBanner
          running={running}
          activeTrial={activeTrial}
          tStudy={tStudy}
        />

        <StudyTrialList
          study={study}
          filteredTrials={filteredTrials}
          issueCount={issueCount}
          filter={filter}
          selectedTrialId={selectedTrialId}
          bestIds={bestIds}
          noImprovement={noImprovement}
          running={running}
          tStudy={tStudy}
          onChangeFilter={setFilter}
          onToggleTrial={(trialId) =>
            setSelectedTrialId((prev) => (prev === trialId ? null : trialId))
          }
          onLocateRun={onLocateRun}
        />
      </div>

      {!running && (
        <div className="shrink-0 bg-card px-4 pb-2.5">
          <StudyExperienceFooter
            study={study}
            tStudy={tStudy}
            onOpenExperienceSettings={onOpenExperienceSettings}
          />
        </div>
      )}
    </div>
  );
}
