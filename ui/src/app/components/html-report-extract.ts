import {
  detectPreviewKind,
  resolveMessageFilePath,
  stripWorkspaceRootMentions,
} from "@/msryzen/lib/file-preview";

// Single-pass linear scanner: backtick spans or contiguous path/URL tokens.
const HTML_CANDIDATE_RE = /`([^`\n]+)`|([A-Za-z0-9_./\\:@?=&%#~+-]+)/g;

const FORBIDDEN_URL_RE =
  /[?=&%#~+@]|:\/\/|^(?:https?|mailto|data|blob|file|ftp):/i;

// Strip both closed code fences and any trailing unclosed fence during streaming
// so code examples never flash report cards.
export const stripCodeFences = (content: string): string => {
  if (!content.includes("```")) return content;
  const parts: string[] = [];
  let cursor = 0;
  while (cursor < content.length) {
    const openIdx = content.indexOf("```", cursor);
    if (openIdx === -1) {
      parts.push(content.slice(cursor));
      break;
    }
    parts.push(content.slice(cursor, openIdx));
    const closeIdx = content.indexOf("```", openIdx + 3);
    if (closeIdx === -1) {
      break;
    }
    cursor = closeIdx + 3;
  }
  return parts.join("");
};

const isHtmlCandidatePath = (posixRaw: string): boolean => {
  const lower = posixRaw.toLowerCase();
  const withoutTrailing = lower.replace(/\/+$/, "");
  if (!withoutTrailing) return false;
  const base = withoutTrailing.split("/").pop() ?? "";
  if (withoutTrailing.endsWith(".html")) return base.length > 5;
  if (withoutTrailing.endsWith(".htm")) return base.length > 4;
  if (withoutTrailing.endsWith("_html")) {
    // Require a path separator or trailing slash so bare identifiers like `render_html` do not match.
    return posixRaw.includes("/") && base.length > 5;
  }
  return false;
};

const normalizeReportPath = (posixPath: string): string | null => {
  if (posixPath.split("/").includes("..")) return null;
  const cleaned = posixPath
    .replace(/^(?:\.\/)+/, "")
    .replace(/^\/+/, "")
    .replace(/\/+$/, "");
  if (!cleaned || cleaned.split("/").includes("..")) return null;
  return cleaned;
};

export const extractAssistantHtmlReports = (
  content: string,
  workspacePath?: string | null
): string[] => {
  if (!content) return [];
  const withoutFences = stripCodeFences(content);
  const sanitized = stripWorkspaceRootMentions(withoutFences, workspacePath);
  const seen = new Set<string>();
  const results: string[] = [];

  for (const match of sanitized.matchAll(HTML_CANDIDATE_RE)) {
    const raw = (match[1] ?? match[2] ?? "").trim().replace(/\.+$/, "");
    if (!raw || FORBIDDEN_URL_RE.test(raw)) continue;

    const posixRaw = raw.replace(/\\/g, "/");
    if (!isHtmlCandidatePath(posixRaw)) continue;

    const candidate = normalizeReportPath(posixRaw);
    if (!candidate) continue;

    const resolved = resolveMessageFilePath(
      candidate,
      sanitized,
      match.index,
      workspacePath
    );
    if (!resolved || detectPreviewKind(resolved) !== "html") continue;

    const normalized = normalizeReportPath(resolved.replace(/\\/g, "/"));
    if (!normalized || seen.has(normalized)) continue;
    seen.add(normalized);
    results.push(normalized);
  }
  return results;
};
