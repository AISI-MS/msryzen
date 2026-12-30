"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import useSWR from "swr";
import { toast } from "sonner";
import { ApiError } from "@/msryzen/api/http";
import { cancelStudy, fetchStudies } from "@/msryzen/api/study-client";
import {
  type StudyTranslator,
  useStudyMessages,
} from "@/msryzen/i18n/study-messages";
import {
  isStudyNoImprovement,
  isTrialSkipped,
  isWinnerTrial,
} from "@/msryzen/lib/study-view-helpers";
import type {
  RunHighlightOverlay,
  RunNodeBadge,
  StudyPhase,
  StudyRecord,
  StudyTrial,
} from "@/msryzen/types";

const RUNNING_PHASES = new Set<StudyPhase>([
  "baseline",
  "exploring",
  "verifying",
]);

export const STUDY_TOOL_NAMES = [
  "study_init",
  "study_record",
  "study_suggest",
  "study_conclude",
] as const;

const STUDY_TOOL_NAME_SET = new Set<string>(STUDY_TOOL_NAMES);

const UNSUPPORTED_STUDY_STATUSES = new Set<number>([404, 405, 501]);

const STUDY_POLL_INTERVAL_MS = 3000;
const STUDY_MUTATE_DEBOUNCE_MS = 250;

export const isStudyPhaseRunning = (phase: StudyPhase): boolean =>
  RUNNING_PHASES.has(phase);

const isPlainRecord = (value: unknown): value is Record<string, unknown> =>
  typeof value === "object" && value !== null && !Array.isArray(value);

// Counts study_* tool invocations and results in chat messages without importing
// @langchain/langgraph-sdk types inside src/msryzen.
export const countStudyToolEvents = (messages: readonly unknown[]): number => {
  let count = 0;
  for (const raw of messages) {
    if (!isPlainRecord(raw)) continue;
    const msgName = raw.name;
    if (typeof msgName === "string" && STUDY_TOOL_NAME_SET.has(msgName)) {
      count += 1;
    }
    const toolCalls = raw.tool_calls;
    if (!Array.isArray(toolCalls)) continue;
    for (const call of toolCalls) {
      if (
        isPlainRecord(call) &&
        typeof call.name === "string" &&
        STUDY_TOOL_NAME_SET.has(call.name)
      ) {
        count += 1;
      }
    }
  }
  return count;
};

const studyStamp = (item: StudyRecord): string =>
  item.updated_at ?? item.created_at ?? "";

const compareStudiesNewestFirst = (a: StudyRecord, b: StudyRecord): number => {
  const stampDiff = studyStamp(b).localeCompare(studyStamp(a));
  if (stampDiff !== 0) return stampDiff;
  return b.study_id.localeCompare(a.study_id);
};

export const sortStudiesNewestFirst = (
  studies: readonly StudyRecord[]
): StudyRecord[] => [...studies].sort(compareStudiesNewestFirst);

// Pick the most recently active study: prefer the latest study with trials,
// unless an even newer study is actively running (e.g. freshly initialized 0-trial run),
// so an abandoned older non-terminal study never shadows a newer concluded one.
export const pickActiveStudy = (
  studies: readonly StudyRecord[]
): StudyRecord | null => {
  if (studies.length === 0) return null;
  const sorted = sortStudiesNewestFirst(studies);
  const latestAny = sorted[0];
  const latestWithTrials = sorted.find((item) => item.trials.length > 0) ?? null;
  if (!latestWithTrials) return latestAny;
  if (
    isStudyPhaseRunning(latestAny.phase) &&
    studyStamp(latestAny) > studyStamp(latestWithTrials)
  ) {
    return latestAny;
  }
  return latestWithTrials;
};

const addNonEmpty = (target: Set<string>, items: readonly string[]): void => {
  for (const item of items) {
    if (item) target.add(item);
  }
};

const classifyTrialRuns = (
  study: StudyRecord,
  winning: Set<string>,
  failed: Set<string>,
  noImprovement: boolean
): void => {
  const bestTrialIds = new Set(study.conclusion?.best_trial_ids ?? []);
  for (const trial of study.trials) {
    if (isWinnerTrial(trial, bestTrialIds, noImprovement)) {
      addNonEmpty(winning, trial.run_ids);
    } else if (isTrialSkipped(trial, study.outcome_kind)) {
      addNonEmpty(failed, trial.run_ids);
    }
  }
};

type PrioritizedBadge = { priority: number; badge: RunNodeBadge };

const buildTrialBadge = (params: {
  trial: StudyTrial;
  bestTrialIds: ReadonlySet<string>;
  noImprovement: boolean;
  outcomeKind: StudyRecord["outcome_kind"];
  trialIndexById: ReadonlyMap<string, number>;
  tStudy: StudyTranslator;
}): PrioritizedBadge => {
  const {
    trial,
    bestTrialIds,
    noImprovement,
    outcomeKind,
    trialIndexById,
    tStudy,
  } = params;
  const note = trial.change_summary || trial.hypothesis || undefined;
  if (trial.role === "holdout_best") {
    const srcIdx = trial.source_trial_id
      ? trialIndexById.get(trial.source_trial_id)
      : undefined;
    const label =
      srcIdx !== undefined
        ? tStudy("nodeBadge.holdoutBestRef", { index: srcIdx })
        : tStudy("nodeBadge.holdoutBest");
    return { priority: 3, badge: { label, tone: "accent", title: note } };
  }
  if (trial.role === "holdout_baseline") {
    return {
      priority: 3,
      badge: {
        label: tStudy("nodeBadge.holdoutBaseline"),
        tone: "neutral",
        title: note,
      },
    };
  }
  if (trial.role === "baseline") {
    return {
      priority: 2,
      badge: { label: tStudy("nodeBadge.baseline"), tone: "neutral", title: note },
    };
  }
  if (isWinnerTrial(trial, bestTrialIds, noImprovement)) {
    const key =
      trial.badge === "pareto" ? "nodeBadge.pareto" : "nodeBadge.best";
    return {
      priority: 4,
      badge: {
        label: tStudy(key, { index: trial.trial_index }),
        tone: "accent",
        title: note,
      },
    };
  }
  if (isTrialSkipped(trial, outcomeKind)) {
    return {
      priority: 1,
      badge: {
        label: tStudy("nodeBadge.skipped", { index: trial.trial_index }),
        tone: "danger",
        title: note,
      },
    };
  }
  return {
    priority: 1,
    badge: {
      label: tStudy("nodeBadge.trial", { index: trial.trial_index }),
      tone: "muted",
      title: note,
    },
  };
};

const isKeyStudyTrial = (
  trial: StudyTrial,
  bestTrialIds: ReadonlySet<string>,
  noImprovement: boolean
): boolean => {
  if (
    trial.role === "baseline" ||
    trial.role === "holdout_baseline" ||
    trial.role === "holdout_best"
  ) {
    return true;
  }
  return isWinnerTrial(trial, bestTrialIds, noImprovement);
};

const collectTrialOverlays = (
  study: StudyRecord,
  bestTrialIds: ReadonlySet<string>,
  noImprovement: boolean,
  tStudy?: StudyTranslator
): { keyRunIds: Set<string>; nodeBadges: Map<string, RunNodeBadge> } => {
  const keyRunIds = new Set<string>();
  const trialIndexById = new Map<string, number>();
  for (const trial of study.trials) {
    trialIndexById.set(trial.trial_id, trial.trial_index);
  }
  const rankedBadges = new Map<string, PrioritizedBadge>();
  for (const trial of study.trials) {
    if (isKeyStudyTrial(trial, bestTrialIds, noImprovement)) {
      addNonEmpty(keyRunIds, trial.run_ids);
    }
    if (!tStudy) continue;
    const candidate = buildTrialBadge({
      trial,
      bestTrialIds,
      noImprovement,
      outcomeKind: study.outcome_kind,
      trialIndexById,
      tStudy,
    });
    for (const runId of trial.run_ids) {
      if (!runId) continue;
      const existing = rankedBadges.get(runId);
      if (!existing || candidate.priority >= existing.priority) {
        rankedBadges.set(runId, candidate);
      }
    }
  }
  const nodeBadges = new Map<string, RunNodeBadge>();
  for (const [runId, entry] of rankedBadges.entries()) {
    nodeBadges.set(runId, entry.badge);
  }
  return { keyRunIds, nodeBadges };
};

const mergeConclusionHighlights = (params: {
  study: StudyRecord;
  noImprovement: boolean;
  emphasized: Set<string>;
  dimmed: Set<string>;
  keyRunIds: Set<string>;
}): void => {
  const { study, noImprovement, emphasized, dimmed, keyRunIds } = params;
  if (!noImprovement) {
    const winningIds = study.conclusion?.winning_run_ids ?? [];
    addNonEmpty(emphasized, winningIds);
    addNonEmpty(keyRunIds, winningIds);
  }
  addNonEmpty(dimmed, study.conclusion?.failed_run_ids ?? []);
  classifyTrialRuns(study, emphasized, dimmed, noImprovement);
  for (const runId of emphasized) dimmed.delete(runId);
};

export const computeStudyRunHighlight = (
  study: StudyRecord | null,
  tStudy?: StudyTranslator
): RunHighlightOverlay | null => {
  if (!study) return null;
  const noImprovement = isStudyNoImprovement(study);
  const emphasized = new Set<string>();
  const dimmed = new Set<string>();
  const bestTrialIds = new Set(study.conclusion?.best_trial_ids ?? []);
  const { keyRunIds, nodeBadges } = collectTrialOverlays(
    study,
    bestTrialIds,
    noImprovement,
    tStudy
  );
  mergeConclusionHighlights({
    study,
    noImprovement,
    emphasized,
    dimmed,
    keyRunIds,
  });
  if (emphasized.size === 0 && dimmed.size === 0 && nodeBadges.size === 0) {
    return null;
  }
  return {
    emphasizedRunIds: emphasized,
    dimmedRunIds: dimmed,
    keyRunIds: keyRunIds.size > 0 ? keyRunIds : undefined,
    nodeBadges: nodeBadges.size > 0 ? nodeBadges : undefined,
  };
};

export type UseThreadStudyParams = {
  deploymentUrl: string;
  workspaceId: string | null;
  threadId: string | null;
};

export type ThreadStudyState = {
  studies: StudyRecord[];
  study: StudyRecord | null;
  selectStudy: (studyId: string) => void;
  isRunning: boolean;
  isCancelling: boolean;
  runHighlight: RunHighlightOverlay | null;
  cancelActiveStudy: () => Promise<void>;
  refresh: () => void;
  onMessagesChange: (messages: readonly unknown[]) => void;
};

export function useThreadStudy(params: UseThreadStudyParams): ThreadStudyState {
  const { deploymentUrl, workspaceId, threadId } = params;
  const { tStudy } = useStudyMessages();
  const [isCancelling, setIsCancelling] = useState(false);
  const [selection, setSelection] = useState<{
    threadId: string | null;
    studyId: string | null;
    knownLatestId: string | null;
  }>({ threadId, studyId: null, knownLatestId: null });

  const swrKey = useMemo(
    () =>
      deploymentUrl && workspaceId && threadId
        ? (["thread-studies", deploymentUrl, workspaceId, threadId] as const)
        : null,
    [deploymentUrl, workspaceId, threadId]
  );

  const { data, mutate } = useSWR(
    swrKey,
    async ([, url, wsId, tid]) => {
      try {
        return await fetchStudies(url, wsId, tid);
      } catch (err) {
        // Older servers without /studies return 404/405/501; treat as empty.
        if (err instanceof ApiError && UNSUPPORTED_STUDY_STATUSES.has(err.status)) {
          return [] as StudyRecord[];
        }
        // Re-throw transient errors so SWR retains the last-good study snapshot.
        throw err;
      }
    },
    {
      refreshInterval: (latest) => {
        const current = pickActiveStudy(latest ?? []);
        return current && isStudyPhaseRunning(current.phase)
          ? STUDY_POLL_INTERVAL_MS
          : 0;
      },
      dedupingInterval: 1000,
      revalidateOnFocus: false,
      revalidateOnReconnect: false,
      shouldRetryOnError: false,
    }
  );

  const studies = useMemo(() => sortStudiesNewestFirst(data ?? []), [data]);
  const defaultStudy = useMemo(() => pickActiveStudy(studies), [studies]);
  const latestStudyId = studies[0]?.study_id ?? null;

  // Keep user's explicit study selection within the same thread until a newer study arrives.
  const explicitSelection =
    selection.threadId === threadId &&
    selection.studyId !== null &&
    selection.knownLatestId === latestStudyId
      ? studies.find((item) => item.study_id === selection.studyId) ?? null
      : null;
  const study = explicitSelection ?? defaultStudy;

  const selectStudy = useCallback(
    (studyId: string) => {
      setSelection({ threadId, studyId, knownLatestId: latestStudyId });
    },
    [threadId, latestStudyId]
  );

  const isRunning = defaultStudy !== null && isStudyPhaseRunning(defaultStudy.phase);
  const runHighlight = useMemo(
    () => computeStudyRunHighlight(study, tStudy),
    [study, tStudy]
  );

  const activityRef = useRef<{ threadId: string | null; count: number }>({
    threadId,
    count: 0,
  });
  const mutateTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);

  const clearPendingMutate = useCallback(() => {
    if (mutateTimerRef.current !== null) {
      clearTimeout(mutateTimerRef.current);
      mutateTimerRef.current = null;
    }
  }, []);

  useEffect(() => {
    clearPendingMutate();
    return clearPendingMutate;
  }, [threadId, clearPendingMutate]);

  const onMessagesChange = useCallback(
    (messages: readonly unknown[]) => {
      const count = countStudyToolEvents(messages);
      const prev = activityRef.current;
      if (prev.threadId !== threadId) {
        activityRef.current = { threadId, count };
        clearPendingMutate();
        return;
      }
      if (count > prev.count && swrKey) {
        clearPendingMutate();
        mutateTimerRef.current = setTimeout(() => {
          mutateTimerRef.current = null;
          void mutate();
        }, STUDY_MUTATE_DEBOUNCE_MS);
      }
      activityRef.current = { threadId, count };
    },
    [threadId, swrKey, mutate, clearPendingMutate]
  );

  const cancelActiveStudy = useCallback(async () => {
    if (!study || !deploymentUrl || !workspaceId || isCancelling) return;
    setIsCancelling(true);
    try {
      const updated = await cancelStudy(
        deploymentUrl,
        workspaceId,
        study.study_id
      );
      toast.success(tStudy("card.stoppedToast"));
      await mutate(
        (prev) => {
          const list = prev ?? [];
          const exists = list.some((item) => item.study_id === updated.study_id);
          return exists
            ? list.map((item) =>
                item.study_id === updated.study_id ? updated : item
              )
            : [updated, ...list];
        },
        { revalidate: true }
      );
    } catch (err) {
      const msg = err instanceof Error ? err.message : String(err);
      toast.error(tStudy("card.stopFailed", { error: msg }));
    } finally {
      setIsCancelling(false);
    }
  }, [study, deploymentUrl, workspaceId, isCancelling, mutate, tStudy]);

  const refresh = useCallback(() => {
    if (swrKey) void mutate();
  }, [swrKey, mutate]);

  return {
    studies,
    study,
    selectStudy,
    isRunning,
    isCancelling,
    runHighlight,
    cancelActiveStudy,
    refresh,
    onMessagesChange,
  };
}
