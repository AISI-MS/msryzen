export type HitlDecisionType = "approve" | "edit" | "reject";

export type RawActionRequest = {
  name: string;
  args: Record<string, unknown>;
  description?: string;
};

export type RawReviewConfig = {
  actionName?: string;
  allowedDecisions?: string[];
  action_name?: string;
  allowed_decisions?: string[];
};

export type NormalizedReviewConfig = {
  actionName: string;
  allowedDecisions: HitlDecisionType[];
};

export type NormalizedApprovalItem = {
  index: number;
  name: string;
  args: Record<string, unknown>;
  description?: string;
  allowedDecisions: HitlDecisionType[];
};

export type HitlDecision =
  | { type: "approve" }
  | { type: "reject"; message?: string }
  | {
      type: "edit";
      edited_action: { name: string; args: Record<string, unknown> };
    };

export type HitlResumePayload = {
  decisions: HitlDecision[];
};

const VALID_DECISIONS = new Set<HitlDecisionType>([
  "approve",
  "edit",
  "reject",
]);
const DEFAULT_ALLOWED_DECISIONS: readonly HitlDecisionType[] = [
  "approve",
  "reject",
];

const isRecord = (value: unknown): value is Record<string, unknown> =>
  typeof value === "object" && value !== null && !Array.isArray(value);

const normalizeAllowedDecisions = (raw: unknown): HitlDecisionType[] => {
  if (!Array.isArray(raw)) return [...DEFAULT_ALLOWED_DECISIONS];
  const filtered: HitlDecisionType[] = [];
  for (const entry of raw) {
    if (
      typeof entry === "string" &&
      VALID_DECISIONS.has(entry as HitlDecisionType) &&
      !filtered.includes(entry as HitlDecisionType)
    ) {
      filtered.push(entry as HitlDecisionType);
    }
  }
  return filtered.length > 0 ? filtered : [...DEFAULT_ALLOWED_DECISIONS];
};

export const normalizeReviewConfig = (
  raw: RawReviewConfig
): NormalizedReviewConfig => {
  let actionName = "";
  if (typeof raw.action_name === "string" && raw.action_name.length > 0) {
    actionName = raw.action_name;
  } else if (typeof raw.actionName === "string") {
    actionName = raw.actionName;
  }
  const rawAllowed = raw.allowed_decisions ?? raw.allowedDecisions;
  return {
    actionName,
    allowedDecisions: normalizeAllowedDecisions(rawAllowed),
  };
};

const parseRawReviewConfigs = (raw: unknown): NormalizedReviewConfig[] => {
  if (!Array.isArray(raw)) return [];
  const configs: NormalizedReviewConfig[] = [];
  for (const item of raw) {
    if (isRecord(item)) {
      configs.push(normalizeReviewConfig(item as RawReviewConfig));
    }
  }
  return configs;
};

const resolveReviewConfigForItem = (
  name: string,
  index: number,
  configs: readonly NormalizedReviewConfig[]
): HitlDecisionType[] => {
  const positional = configs[index];
  if (positional && positional.actionName === name) {
    return [...positional.allowedDecisions];
  }
  const byName = configs.find((cfg) => cfg.actionName === name);
  if (byName) return [...byName.allowedDecisions];
  return [...DEFAULT_ALLOWED_DECISIONS];
};

// Preserves exact action_requests order without collapsing duplicate tool names.
export const normalizeHitlInterrupt = (
  interruptValue: unknown
): NormalizedApprovalItem[] => {
  if (!isRecord(interruptValue)) return [];
  const rawRequests = interruptValue.action_requests;
  if (!Array.isArray(rawRequests) || rawRequests.length === 0) return [];

  const configs = parseRawReviewConfigs(interruptValue.review_configs);
  const items: NormalizedApprovalItem[] = [];

  for (let i = 0; i < rawRequests.length; i += 1) {
    const entry = rawRequests[i];
    if (!isRecord(entry) || typeof entry.name !== "string" || !entry.name) {
      continue;
    }
    const args = isRecord(entry.args) ? entry.args : {};
    const description =
      typeof entry.description === "string" ? entry.description : undefined;
    items.push({
      index: items.length,
      name: entry.name,
      args,
      description,
      allowedDecisions: resolveReviewConfigForItem(entry.name, i, configs),
    });
  }

  return items;
};

const sanitizeDecision = (
  item: NormalizedApprovalItem,
  decision: HitlDecision
): HitlDecision => {
  if (decision.type === "approve") return { type: "approve" };
  if (decision.type === "reject") {
    const trimmed = decision.message?.trim() ?? "";
    return trimmed ? { type: "reject", message: trimmed } : { type: "reject" };
  }
  return {
    type: "edit",
    edited_action: {
      name: decision.edited_action.name || item.name,
      args: decision.edited_action.args,
    },
  };
};

// Fail-closed: enforces 1:1 parity between action_requests and submitted decisions.
export const buildHitlDecisionsPayload = (
  items: readonly NormalizedApprovalItem[],
  draftDecisions: readonly HitlDecision[]
): HitlResumePayload => {
  if (items.length === 0) {
    throw new Error("Cannot build HITL payload for empty action_requests.");
  }
  if (draftDecisions.length !== items.length) {
    throw new Error(
      `Decision count (${draftDecisions.length}) must equal action_requests count (${items.length}).`
    );
  }
  return {
    decisions: items.map((item, idx) =>
      sanitizeDecision(item, draftDecisions[idx])
    ),
  };
};

export const buildBatchDecisionPayload = (
  items: readonly NormalizedApprovalItem[],
  action: "approve" | "reject",
  message?: string
): HitlResumePayload => {
  const trimmed = message?.trim() ?? "";
  const singleDecision: HitlDecision =
    action === "approve"
      ? { type: "approve" }
      : { type: "reject", ...(trimmed ? { message: trimmed } : {}) };
  const drafts: HitlDecision[] = items.map(() => ({ ...singleDecision }));
  return buildHitlDecisionsPayload(items, drafts);
};

// Matches pending tool calls on the active AI turn to approval items sequentially by name.
export const matchPendingApprovalCallIds = (
  toolCalls: ReadonlyArray<{ id: string; name: string; status: string }>,
  items: readonly NormalizedApprovalItem[]
): Set<string> => {
  const matched = new Set<string>();
  if (items.length === 0) return matched;

  const remaining = items.map((item) => item.name);
  for (const call of toolCalls) {
    if (call.status !== "pending" && call.status !== "interrupted") continue;
    const matchIdx = remaining.indexOf(call.name);
    if (matchIdx !== -1) {
      matched.add(call.id);
      remaining.splice(matchIdx, 1);
    }
  }
  return matched;
};

type DangerRule = {
  label: string;
  pattern: RegExp;
};

const DANGEROUS_COMMAND_RULES: readonly DangerRule[] = [
  {
    label: "rm -rf / recursive delete",
    pattern: /\brm\s+(?:-[a-zA-Z]*[rf][a-zA-Z]*\b|--recursive|--force)/i,
  },
  {
    label: "sudo / privilege escalation",
    pattern: /(?:^|[;&|]\s*)(?:sudo|su|doas)\b/i,
  },
  {
    label: "chmod / chown",
    pattern: /\b(?:chmod|chown)\b/i,
  },
  {
    label: "mkfs / disk format",
    pattern: /\b(?:mkfs(?:\.[a-z0-9]+)?|fdisk|parted|format-volume)\b/i,
  },
  {
    label: "dd raw disk write",
    pattern: /\bdd\s+[^\n]*(?:if=|of=)/i,
  },
  {
    label: "pipe remote script to shell",
    pattern: /\b(?:curl|wget)\b[^\n|]*\|\s*(?:sh|bash|zsh|pwsh|powershell|python\d?)\b/i,
  },
  {
    label: "del /f or rmdir /s",
    pattern: /\b(?:del\s+\/[fqs]|(?:rmdir|rd)\s+\/[sq])/i,
  },
  {
    label: "Remove-Item",
    pattern: /\bRemove-Item\b/i,
  },
  {
    label: "kill -9 / shutdown",
    pattern: /\b(?:kill\s+-9|shutdown|reboot)\b/i,
  },
  {
    label: "write to /dev/",
    pattern: />\s*\/dev\/(?!null\b)/i,
  },
];

export const detectDangerousCommandPatterns = (command: string): string[] => {
  if (!command.trim()) return [];
  const hits: string[] = [];
  for (const rule of DANGEROUS_COMMAND_RULES) {
    if (rule.pattern.test(command)) {
      hits.push(rule.label);
    }
  }
  return hits;
};
