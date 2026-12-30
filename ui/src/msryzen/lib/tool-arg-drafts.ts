export type ArgParseErrorCode =
  | "invalid_number"
  | "invalid_boolean"
  | "invalid_json";

export type ParseArgResult =
  | { ok: true; value: unknown }
  | { ok: false; error: ArgParseErrorCode };

export type ValidateArgsResult =
  | { ok: true; args: Record<string, unknown> }
  | { ok: false; errors: Record<string, ArgParseErrorCode> };

export const serializeArgDraft = (value: unknown): string => {
  if (typeof value === "string") return value;
  if (typeof value === "number" || typeof value === "boolean") {
    return String(value);
  }
  if (value === undefined) return "";
  return JSON.stringify(value, null, 2);
};

export const initArgDrafts = (
  originalArgs: Record<string, unknown>
): Record<string, string> => {
  const drafts: Record<string, string> = {};
  for (const [key, value] of Object.entries(originalArgs ?? {})) {
    drafts[key] = serializeArgDraft(value);
  }
  return drafts;
};

// Parse raw draft strictly against the original field type on submit so
// typing decimals ("0.", "0.01") or string JSON never mangles keystrokes.
export const parseEditedArgDraft = (
  raw: string,
  original: unknown
): ParseArgResult => {
  if (typeof original === "string") return { ok: true, value: raw };
  const trimmed = raw.trim();
  if (typeof original === "number") {
    const parsed = Number(trimmed);
    if (trimmed !== "" && Number.isFinite(parsed)) {
      return { ok: true, value: parsed };
    }
    return { ok: false, error: "invalid_number" };
  }
  if (typeof original === "boolean") {
    const lower = trimmed.toLowerCase();
    if (lower === "true") return { ok: true, value: true };
    if (lower === "false") return { ok: true, value: false };
    return { ok: false, error: "invalid_boolean" };
  }
  if (typeof original === "object" && original !== null) {
    try {
      return { ok: true, value: JSON.parse(raw) };
    } catch {
      return { ok: false, error: "invalid_json" };
    }
  }
  if (original === null && trimmed === "null") {
    return { ok: true, value: null };
  }
  return { ok: true, value: raw };
};

export const validateAndParseArgs = (
  originalArgs: Record<string, unknown>,
  drafts: Record<string, string>
): ValidateArgsResult => {
  const parsed: Record<string, unknown> = {};
  const errors: Record<string, ArgParseErrorCode> = {};

  for (const [key, original] of Object.entries(originalArgs ?? {})) {
    const raw = key in drafts ? drafts[key] : serializeArgDraft(original);
    const result = parseEditedArgDraft(raw, original);
    if (result.ok) parsed[key] = result.value;
    else errors[key] = result.error;
  }

  return Object.keys(errors).length > 0
    ? { ok: false, errors }
    : { ok: true, args: parsed };
};
