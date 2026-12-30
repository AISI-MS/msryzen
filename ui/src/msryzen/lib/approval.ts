import type { Locale, Translator } from "@/msryzen/i18n";
import { translate } from "@/msryzen/i18n";
import type { ApprovalMode, ApprovalOption } from "@/msryzen/types";

export const DEFAULT_APPROVAL_MODE: ApprovalMode = "auto";

const THREAD_MODES_KEY = "msryzen:thread-approval-modes";
const YOLO_CONFIRMED_KEY = "msryzen:yolo-confirmed";

export const isApprovalMode = (value: unknown): value is ApprovalMode =>
  value === "ask" || value === "auto" || value === "yolo";

export const getApprovalOptions = (
  tOrLocale: Translator | Locale = "zh"
): readonly ApprovalOption[] => {
  const lookup: Translator =
    typeof tOrLocale === "function"
      ? tOrLocale
      : (key, params) => translate(key, tOrLocale, params);

  return [
    {
      value: "ask",
      label: lookup("approval.ask.label"),
      description: lookup("approval.ask.desc"),
    },
    {
      value: "auto",
      label: lookup("approval.auto.label"),
      description: lookup("approval.auto.desc"),
    },
    {
      value: "yolo",
      label: lookup("approval.yolo.label"),
      description: lookup("approval.yolo.desc"),
    },
  ];
};

const readStoreMap = (): Record<string, ApprovalMode> => {
  if (typeof window === "undefined") return {};
  try {
    const raw = window.localStorage.getItem(THREAD_MODES_KEY);
    if (!raw) return {};
    const parsed: unknown = JSON.parse(raw);
    if (!parsed || typeof parsed !== "object") return {};
    const result: Record<string, ApprovalMode> = {};
    for (const [key, val] of Object.entries(parsed)) {
      if (isApprovalMode(val)) result[key] = val;
    }
    return result;
  } catch {
    return {};
  }
};

export const readThreadApprovalMode = (
  threadId: string | null
): ApprovalMode => {
  if (!threadId) return DEFAULT_APPROVAL_MODE;
  return readStoreMap()[threadId] ?? DEFAULT_APPROVAL_MODE;
};

export const writeThreadApprovalMode = (
  threadId: string,
  mode: ApprovalMode
): void => {
  if (typeof window === "undefined") return;
  try {
    const next = { ...readStoreMap(), [threadId]: mode };
    window.localStorage.setItem(THREAD_MODES_KEY, JSON.stringify(next));
  } catch {
    // Ignore storage quota or private-mode errors; server metadata still persists the mode.
  }
};

export const hasConfirmedYolo = (): boolean => {
  if (typeof window === "undefined") return false;
  try {
    return window.localStorage.getItem(YOLO_CONFIRMED_KEY) === "1";
  } catch {
    return false;
  }
};

export const markYoloConfirmed = (): void => {
  if (typeof window === "undefined") return;
  try {
    window.localStorage.setItem(YOLO_CONFIRMED_KEY, "1");
  } catch {
    // Ignore storage errors; user will simply be asked again next time.
  }
};
