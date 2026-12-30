"use client";

import React, { useMemo } from "react";
import { StudyTrendStrip } from "@/msryzen/components/StudyOutcomeRenderers";
import type { StudyTranslator } from "@/msryzen/i18n/study-messages";
import {
  formatCompactNumber,
  isBaselineTrial,
  isTrialSkipped,
  isWinnerTrial,
} from "@/msryzen/lib/study-view-helpers";
import type { StudyObjectiveSpec, StudyRecord, StudyTrial } from "@/msryzen/types";

type ChartPoint = {
  trial: StudyTrial;
  value: number;
  x: number;
  y: number;
  isBaseline: boolean;
  isBest: boolean;
};

type HoldoutSummary = {
  baselineValue: number;
  bestValue: number;
  unit?: string | null;
  direction?: "max" | "min" | null;
};

const SVG_WIDTH = 420;
const SVG_HEIGHT = 132;
const PAD_LEFT = 46;
const PAD_RIGHT = 14;
const PAD_TOP = 14;
const PAD_BOTTOM = 24;

const findPrimaryScalarSpec = (study: StudyRecord): StudyObjectiveSpec | null =>
  study.objective_spec.find((spec) => spec.kind === "scalar") ?? null;

const readNumericOutcome = (trial: StudyTrial, key: string): number | null => {
  const matched = trial.outcomes.find(
    (item) => item.key === key && typeof item.value === "number"
  );
  return typeof matched?.value === "number" && Number.isFinite(matched.value)
    ? matched.value
    : null;
};

const computeHoldoutSummary = (
  study: StudyRecord,
  spec: StudyObjectiveSpec
): HoldoutSummary | null => {
  const hoBase = study.trials.find((t) => t.role === "holdout_baseline");
  const hoBest = study.trials.find((t) => t.role === "holdout_best");
  if (!hoBase || !hoBest) return null;
  const baselineValue = readNumericOutcome(hoBase, spec.key);
  const bestValue = readNumericOutcome(hoBest, spec.key);
  if (baselineValue === null || bestValue === null) return null;
  return {
    baselineValue,
    bestValue,
    unit: spec.unit,
    direction: spec.direction,
  };
};

const formatMetricText = (value: number, unit?: string | null): string => {
  const num = formatCompactNumber(value);
  if (!unit) return num;
  return unit === "%" ? `${num}%` : `${num} ${unit}`;
};

const formatAxisTick = (value: number): string => {
  if (Math.abs(value) >= 10000) return `${(value / 1000).toFixed(1)}k`;
  return formatCompactNumber(value);
};

const buildChartGeometry = (
  study: StudyRecord,
  spec: StudyObjectiveSpec
): {
  points: ChartPoint[];
  minVal: number;
  maxVal: number;
  baselineVal: number | null;
  baselineY: number | null;
  polyline: string;
} | null => {
  const bestIds = new Set(study.conclusion?.best_trial_ids ?? []);
  // Exclude holdout split rows so the plotted curve strictly tracks train progression.
  const trainTrials = study.trials.filter(
    (trial) =>
      trial.role !== "holdout_baseline" &&
      trial.role !== "holdout_best" &&
      !isTrialSkipped(trial, study.outcome_kind)
  );
  const entries: Array<{ trial: StudyTrial; value: number }> = [];
  for (const trial of trainTrials) {
    const val = readNumericOutcome(trial, spec.key);
    if (val !== null) entries.push({ trial, value: val });
  }
  if (entries.length < 2) return null;

  const vals = entries.map((e) => e.value);
  let rawMin = Math.min(...vals);
  let rawMax = Math.max(...vals);
  if (Math.abs(rawMax - rawMin) < 1e-9) {
    const pad = Math.max(1, Math.abs(rawMax) * 0.1);
    rawMin -= pad;
    rawMax += pad;
  } else {
    const spanPad = (rawMax - rawMin) * 0.14;
    rawMin -= spanPad;
    rawMax += spanPad;
  }

  const plotW = SVG_WIDTH - PAD_LEFT - PAD_RIGHT;
  const plotH = SVG_HEIGHT - PAD_TOP - PAD_BOTTOM;
  const toX = (idx: number) =>
    PAD_LEFT + (entries.length === 1 ? plotW / 2 : (idx / (entries.length - 1)) * plotW);
  const toY = (val: number) =>
    PAD_TOP + (1 - (val - rawMin) / (rawMax - rawMin)) * plotH;

  const baselineEntry = entries.find((e) => isBaselineTrial(e.trial)) ?? null;
  const points: ChartPoint[] = entries.map((entry, idx) => ({
    trial: entry.trial,
    value: entry.value,
    x: toX(idx),
    y: toY(entry.value),
    isBaseline: isBaselineTrial(entry.trial),
    isBest: isWinnerTrial(entry.trial, bestIds, false),
  }));

  return {
    points,
    minVal: Math.min(...vals),
    maxVal: Math.max(...vals),
    baselineVal: baselineEntry ? baselineEntry.value : null,
    baselineY: baselineEntry ? toY(baselineEntry.value) : null,
    polyline: points.map((pt) => `${pt.x.toFixed(1)},${pt.y.toFixed(1)}`).join(" "),
  };
};

const dotFillClass = (pt: ChartPoint, selected: boolean): string => {
  if (pt.isBest) return "fill-teal-600 stroke-background dark:fill-teal-400";
  if (pt.isBaseline) return "fill-background stroke-foreground";
  if (selected) return "fill-foreground stroke-background";
  return "fill-muted-foreground stroke-background";
};

type ChartGeometry = NonNullable<ReturnType<typeof buildChartGeometry>>;

type ChartPlotSvgProps = {
  spec: StudyObjectiveSpec;
  geometry: ChartGeometry;
  selectedTrialId: string | null;
  tStudy: StudyTranslator;
  onSelectTrial: (trialId: string) => void;
};

function ChartPlotSvg(props: ChartPlotSvgProps) {
  const { spec, geometry, selectedTrialId, tStudy, onSelectTrial } = props;
  const maxY = geometry.points.reduce((acc, pt) => Math.min(acc, pt.y), SVG_HEIGHT);
  const minY = geometry.points.reduce((acc, pt) => Math.max(acc, pt.y), 0);

  return (
    <svg
      viewBox={`0 0 ${SVG_WIDTH} ${SVG_HEIGHT}`}
      className="h-[132px] w-full overflow-visible"
      role="img"
      aria-label={spec.label}
    >
      <line
        x1={PAD_LEFT}
        y1={PAD_TOP}
        x2={SVG_WIDTH - PAD_RIGHT}
        y2={PAD_TOP}
        className="stroke-line/60"
        strokeWidth={1}
      />
      <line
        x1={PAD_LEFT}
        y1={SVG_HEIGHT - PAD_BOTTOM}
        x2={SVG_WIDTH - PAD_RIGHT}
        y2={SVG_HEIGHT - PAD_BOTTOM}
        className="stroke-line"
        strokeWidth={1}
      />
      {geometry.baselineY !== null && (
        <line
          x1={PAD_LEFT}
          y1={geometry.baselineY}
          x2={SVG_WIDTH - PAD_RIGHT}
          y2={geometry.baselineY}
          className="stroke-fg-subtle/70"
          strokeWidth={1}
          strokeDasharray="4 3"
        />
      )}
      <text
        x={PAD_LEFT - 6}
        y={Math.max(PAD_TOP + 4, Math.min(SVG_HEIGHT - PAD_BOTTOM - 12, maxY + 3))}
        textAnchor="end"
        className="fill-fg-subtle font-mono text-[10px]"
      >
        {formatAxisTick(geometry.maxVal)}
      </text>
      <text
        x={PAD_LEFT - 6}
        y={Math.min(SVG_HEIGHT - PAD_BOTTOM, Math.max(PAD_TOP + 16, minY + 3))}
        textAnchor="end"
        className="fill-fg-subtle font-mono text-[10px]"
      >
        {formatAxisTick(geometry.minVal)}
      </text>
      <polyline
        fill="none"
        points={geometry.polyline}
        className="stroke-foreground/55"
        strokeWidth={1.5}
        strokeLinejoin="round"
        strokeLinecap="round"
      />
      {geometry.points.map((pt) => {
        const selected = pt.trial.trial_id === selectedTrialId;
        const radius = selected || pt.isBest ? 4.5 : 3.25;
        const tip = `#${pt.trial.trial_index} · ${formatMetricText(pt.value, spec.unit)}`;
        return (
          <g
            key={pt.trial.trial_id}
            role="button"
            tabIndex={0}
            aria-label={tip}
            onClick={() => onSelectTrial(pt.trial.trial_id)}
            onKeyDown={(event) => {
              if (event.key === "Enter" || event.key === " ") {
                event.preventDefault();
                onSelectTrial(pt.trial.trial_id);
              }
            }}
            className="cursor-pointer focus:outline-none"
          >
            <title>{tip}</title>
            <circle cx={pt.x} cy={pt.y} r={10} className="fill-transparent" />
            <circle
              cx={pt.x}
              cy={pt.y}
              r={radius}
              strokeWidth={selected ? 2 : 1.5}
              className={dotFillClass(pt, selected)}
            />
          </g>
        );
      })}
      <text x={PAD_LEFT} y={SVG_HEIGHT - 6} className="fill-fg-subtle font-mono text-[10px]">
        #{geometry.points[0].trial.trial_index}
      </text>
      <text
        x={SVG_WIDTH - PAD_RIGHT}
        y={SVG_HEIGHT - 6}
        textAnchor="end"
        className="fill-fg-subtle font-mono text-[10px]"
      >
        #{geometry.points[geometry.points.length - 1].trial.trial_index}
      </text>
      {geometry.baselineVal !== null && (
        <text
          x={SVG_WIDTH - PAD_RIGHT}
          y={PAD_TOP - 4}
          textAnchor="end"
          className="fill-fg-subtle font-mono text-[10px]"
        >
          {tStudy("panel.chartBaseline")} {formatAxisTick(geometry.baselineVal)}
        </text>
      )}
    </svg>
  );
}

function HoldoutSummaryRow(props: { holdout: HoldoutSummary; tStudy: StudyTranslator }) {
  const { holdout, tStudy } = props;
  const diff = holdout.bestValue - holdout.baselineValue;
  const pct =
    Math.abs(holdout.baselineValue) > 1e-9
      ? (diff / Math.abs(holdout.baselineValue)) * 100
      : null;
  const sign = diff > 0 ? "+" : "";
  const pctText = pct !== null ? ` / ${sign}${pct.toFixed(1)}%` : "";
  const improved = holdout.direction === "min" ? diff < 0 : diff > 0;

  return (
    <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg bg-surface px-2.5 py-1.5 text-[11px]">
      <span className="font-medium text-fg-muted">{tStudy("panel.holdoutSummary")}</span>
      <span className="inline-flex items-center gap-1.5 font-mono tabular-nums text-foreground">
        <span>
          {formatMetricText(holdout.baselineValue, holdout.unit)} →{" "}
          {formatMetricText(holdout.bestValue, holdout.unit)}
        </span>
        <span className={improved ? "text-teal-700 dark:text-teal-400" : "text-fg-muted"}>
          ({sign}{formatCompactNumber(diff)}{pctText})
        </span>
      </span>
    </div>
  );
}

export type StudyTrendChartProps = {
  study: StudyRecord;
  selectedTrialId: string | null;
  tStudy: StudyTranslator;
  onSelectTrial: (trialId: string) => void;
  onLocateRun?: (runId: string) => void;
};

export function StudyTrendChart(props: StudyTrendChartProps) {
  const { study, selectedTrialId, tStudy, onSelectTrial, onLocateRun } = props;

  const spec = useMemo(() => {
    if (study.outcome_kind === "boolean" || study.outcome_kind === "discovery") {
      return null;
    }
    return findPrimaryScalarSpec(study);
  }, [study]);

  const geometry = useMemo(
    () => (spec ? buildChartGeometry(study, spec) : null),
    [study, spec]
  );

  const holdout = useMemo(
    () => (spec ? computeHoldoutSummary(study, spec) : null),
    [study, spec]
  );

  if (!spec || !geometry) {
    return (
      <StudyTrendStrip
        study={study}
        tStudy={tStudy}
        onLocateRun={onLocateRun}
      />
    );
  }

  return (
    <div className="flex flex-col gap-2">
      <div className="flex items-center justify-between gap-2 text-[11px] text-fg-subtle">
        <span className="truncate font-medium text-fg-muted">{spec.label}</span>
        <span className="shrink-0">{tStudy("panel.trainSeriesNote")}</span>
      </div>
      <ChartPlotSvg
        spec={spec}
        geometry={geometry}
        selectedTrialId={selectedTrialId}
        tStudy={tStudy}
        onSelectTrial={onSelectTrial}
      />
      {holdout && <HoldoutSummaryRow holdout={holdout} tStudy={tStudy} />}
    </div>
  );
}
