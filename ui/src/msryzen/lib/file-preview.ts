import { isSafeHttpUrl } from "@/msryzen/lib/web-preview";

export type PreviewKind = "table" | "image" | "markdown" | "html" | "web" | "text";

export type ParsedTable = {
  headers: string[];
  rows: string[][];
};

const IMAGE_EXTENSIONS = new Set(["png", "jpg", "jpeg", "svg", "webp", "gif"]);
const TABLE_EXTENSIONS = new Set(["tsv", "csv", "feature", "ms1ft", "pin"]);
const MARKDOWN_EXTENSIONS = new Set(["md", "markdown"]);
const HTML_EXTENSIONS = new Set(["html", "htm"]);
const TEXT_PREVIEW_EXTENSIONS = new Set(["txt", "log", "json", "yml", "yaml"]);
const GENERIC_FILE_EXT_RE = /\.[A-Za-z][A-Za-z0-9]{0,7}$/;

type DirectoryMention = {
  dir: string;
  index: number;
  endIndex: number;
  hasTrailingSlash: boolean;
  isRunDir: boolean;
};

const DIR_MENTION_RE =
  /(?<![A-Za-z0-9_./-])(\/?)((?:runs|data)\/[A-Za-z0-9_.-]+(?:\/[A-Za-z0-9_.-]+)*)(\/?)/g;

const HEADING_LINE_RE = /\n[ \t]*#{1,6}[ \t]/;
const BLANK_LINE_RE = /\n[ \t]*\n/;
const LIST_ITEM_LINE_RE = /^[ \t]*(?:[-*+]|\d+[.)])[ \t]+/;
const WINDOWS_DRIVE_RE = /^[A-Za-z]:\//;

const escapeRegExp = (value: string): string =>
  value.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");

const normalizePosixRoot = (workspacePath: string | null | undefined): string => {
  if (!workspacePath) return "";
  return workspacePath.trim().replace(/\\/g, "/").replace(/\/+$/, "");
};

/** Strip the active workspace root prefix from a host path when present. */
export const stripWorkspacePrefix = (
  rawPath: string,
  workspacePath?: string | null
): string => {
  const posix = rawPath.trim().replace(/\\/g, "/");
  const root = normalizePosixRoot(workspacePath);
  if (!root) return posix;
  const isWin = WINDOWS_DRIVE_RE.test(root);
  const cmpPath = isWin ? posix.toLowerCase() : posix;
  const cmpRoot = isWin ? root.toLowerCase() : root;
  if (cmpPath === cmpRoot) return "";
  if (cmpPath.startsWith(`${cmpRoot}/`)) {
    return posix.slice(root.length + 1);
  }
  return posix;
};

/** Strip occurrences of the active workspace root path from message prose before path scanning. */
export const stripWorkspaceRootMentions = (
  content: string,
  workspacePath?: string | null
): string => {
  const posix = content.replace(/\\/g, "/");
  const root = normalizePosixRoot(workspacePath);
  if (!root) return posix;
  const flags = WINDOWS_DRIVE_RE.test(root) ? "gi" : "g";
  const escaped = escapeRegExp(root);
  return posix
    .replace(new RegExp(`${escaped}/`, flags), "")
    .replace(new RegExp(`${escaped}(?![A-Za-z0-9_.-])`, flags), "");
};

const normalizeRelativePath = (raw: string): string =>
  raw.trim().replace(/\\/g, "/").replace(/^(?:\/+|\.\/)+/, "");

const hasTraversalSegment = (path: string): boolean =>
  path.split("/").includes("..");

const isLikelyFileSegment = (segment: string): boolean => {
  if (isHtmlReportDirName(segment)) return false;
  return isPreviewableExtension(segment) || GENERIC_FILE_EXT_RE.test(segment);
};

const normalizeDirectoryMention = (
  rawPath: string,
  hasTrailingSlash: boolean
): string | null => {
  const cleaned = rawPath.replace(/\/+$/, "").replace(/\.+$/, "");
  const parts = cleaned.split("/").filter(Boolean);
  if (parts.length < 2 || parts.includes("..")) return null;
  if (hasTrailingSlash) return parts.join("/");
  const last = parts[parts.length - 1];
  if (parts.length >= 3 && isLikelyFileSegment(last)) {
    return parts.slice(0, -1).join("/");
  }
  if (
    parts.length === 2 &&
    (isPreviewableExtension(last) ||
      (parts[0] === "data" && GENERIC_FILE_EXT_RE.test(last)))
  ) {
    return null;
  }
  return parts.join("/");
};

const collectDirectoryMentions = (content: string): DirectoryMention[] => {
  const mentions: DirectoryMention[] = [];
  for (const match of content.matchAll(DIR_MENTION_RE)) {
    const hasTrailingSlash = Boolean(match[3]);
    const dir = normalizeDirectoryMention(match[2], hasTrailingSlash);
    if (dir && match.index !== undefined) {
      mentions.push({
        dir,
        index: match.index,
        endIndex: match.index + match[0].length,
        hasTrailingSlash,
        isRunDir: dir.startsWith("runs/"),
      });
    }
  }
  return mentions;
};

const isWithinSameParagraph = (between: string): boolean =>
  !HEADING_LINE_RE.test(between) && !BLANK_LINE_RE.test(between);

const isLocalDirectoryScope = (
  content: string,
  mention: DirectoryMention,
  targetOffset: number
): boolean => {
  if (mention.endIndex > targetOffset) return false;
  const between = content.slice(mention.endIndex, targetOffset);
  if (HEADING_LINE_RE.test(between)) return false;
  if (!BLANK_LINE_RE.test(between)) return true;
  if (!mention.isRunDir && !mention.hasTrailingSlash) return false;

  const blankMatch = BLANK_LINE_RE.exec(between);
  if (!blankMatch) return false;
  const beforeBlank = between.slice(0, blankMatch.index).trimEnd();
  if (!/[:：]$/.test(beforeBlank)) return false;
  const afterBlank = between.slice(blankMatch.index + blankMatch[0].length);
  if (BLANK_LINE_RE.test(afterBlank)) return false;
  const lines = afterBlank.split("\n");
  return (
    lines.length > 0 &&
    lines.every((line) => LIST_ITEM_LINE_RE.test(line) || /^[ \t]/.test(line))
  );
};

const pickLocalDirectory = (
  mentions: DirectoryMention[],
  content: string,
  targetOffset: number
): DirectoryMention | null => {
  if (mentions.length === 0 || targetOffset < 0) return null;
  let nearest: DirectoryMention | null = null;
  for (const mention of mentions) {
    if (mention.endIndex <= targetOffset) {
      nearest = mention;
    } else {
      break;
    }
  }
  if (!nearest) return null;
  return isLocalDirectoryScope(content, nearest, targetOffset) ? nearest : null;
};

const findScopedFullPath = (
  matches: RegExpMatchArray[],
  content: string,
  targetOffset: number
): string | null => {
  let preceding: RegExpMatchArray | null = null;
  let following: RegExpMatchArray | null = null;
  for (const match of matches) {
    const idx = match.index;
    if (idx === undefined) continue;
    const prefix = idx >= 3 ? content.slice(idx - 3, idx) : "";
    if (prefix === "://") continue;
    if (idx < targetOffset) {
      preceding = match;
    } else if (!following && idx > targetOffset) {
      const between = content.slice(targetOffset, idx);
      if (isWithinSameParagraph(between)) {
        following = match;
      }
    }
  }
  const chosen = preceding ?? following;
  if (!chosen) return null;
  const candidate = normalizeRelativePath(chosen[1]);
  return candidate && !hasTraversalSegment(candidate) ? candidate : null;
};

const resolveBareFileName = (
  normalized: string,
  messageContent: string,
  matchOffset?: number,
  workspacePath?: string | null
): string => {
  const posixRaw = messageContent.replace(/\\/g, "/");
  const sanitized = stripWorkspaceRootMentions(posixRaw, workspacePath);
  const escaped = escapeRegExp(normalized);
  const bareMatch = sanitized.match(
    new RegExp(`(?<![A-Za-z0-9_./-])${escaped}(?![A-Za-z0-9_.-])`)
  );
  const offsetValid =
    typeof matchOffset === "number" && sanitized.length === posixRaw.length;
  const targetOffset = offsetValid
    ? matchOffset
    : (bareMatch?.index ?? sanitized.indexOf(normalized));

  const fullPathMatches = [
    ...sanitized.matchAll(
      new RegExp(`([A-Za-z0-9_./-]+/${escaped})(?![A-Za-z0-9_.-])`, "g")
    ),
  ];
  const explicitMatch = findScopedFullPath(
    fullPathMatches,
    sanitized,
    targetOffset
  );
  if (explicitMatch) return explicitMatch;

  const localDir = pickLocalDirectory(
    collectDirectoryMentions(sanitized),
    sanitized,
    targetOffset
  );
  return localDir ? `${localDir.dir}/${normalized}` : normalized;
};

export const isPreviewableExtension = (path: string): boolean => {
  const ext = getExtension(path);
  return (
    HTML_EXTENSIONS.has(ext) ||
    IMAGE_EXTENSIONS.has(ext) ||
    MARKDOWN_EXTENSIONS.has(ext) ||
    TABLE_EXTENSIONS.has(ext) ||
    TEXT_PREVIEW_EXTENSIONS.has(ext) ||
    isHtmlReportDirName(path)
  );
};

/** Resolve a file path or bare filename mentioned in assistant markdown to a workspace-relative path. */
export const resolveMessageFilePath = (
  raw: string,
  messageContent: string,
  matchOffset?: number,
  workspacePath?: string | null
): string | null => {
  const trimmed = raw.trim();
  if (
    !trimmed ||
    trimmed.length > 260 ||
    /[\s<>"'`]/.test(trimmed) ||
    /^(https?:|mailto:|data:|blob:|#)/i.test(trimmed)
  ) {
    return null;
  }
  const stripped = stripWorkspacePrefix(trimmed, workspacePath);
  const normalized = normalizeRelativePath(stripped);
  if (!normalized || hasTraversalSegment(normalized)) return null;
  if (!isPreviewableExtension(normalized)) return null;
  if (normalized.includes("/")) return normalized;
  return resolveBareFileName(
    normalized,
    messageContent,
    matchOffset,
    workspacePath
  );
};

export const getFileName = (path: string): string => {
  const cleaned = path.replace(/\/+$/, "");
  return cleaned.split(/[\\/]/).filter(Boolean).pop() ?? path;
};

export const getExtension = (path: string): string => {
  const name = getFileName(path);
  const dotIndex = name.lastIndexOf(".");
  if (dotIndex <= 0) return "";
  return name.slice(dotIndex + 1).toLowerCase();
};

export const isHtmlReportDirName = (nameOrPath: string): boolean => {
  const name = getFileName(nameOrPath).toLowerCase();
  return name.endsWith("_html");
};

export const detectPreviewKind = (
  path: string,
  hint?: string | null
): PreviewKind => {
  const normalizedHint = (hint ?? "").toLowerCase();
  if (normalizedHint === "web" || isSafeHttpUrl(path)) {
    return "web";
  }
  if (normalizedHint === "html" || normalizedHint === "html_report") {
    return "html";
  }
  if (normalizedHint === "image") return "image";
  if (normalizedHint === "markdown") return "markdown";
  if (normalizedHint === "table") return "table";

  const ext = getExtension(path);
  if (HTML_EXTENSIONS.has(ext) || isHtmlReportDirName(path)) return "html";
  if (IMAGE_EXTENSIONS.has(ext)) return "image";
  if (MARKDOWN_EXTENSIONS.has(ext)) return "markdown";
  if (TABLE_EXTENSIONS.has(ext)) return "table";
  return "text";
};

const detectDelimiter = (content: string, path: string): "\t" | "," => {
  const ext = getExtension(path);
  if (ext === "csv") return ",";
  if (TABLE_EXTENSIONS.has(ext)) return "\t";
  const firstLine = content.split(/\r?\n/, 1)[0] ?? "";
  return firstLine.includes("\t") ? "\t" : ",";
};

const parseCsvLine = (line: string): string[] => {
  const cells: string[] = [];
  let current = "";
  let inQuotes = false;
  for (let i = 0; i < line.length; i += 1) {
    const ch = line[i];
    if (ch === '"') {
      const next = line[i + 1];
      if (inQuotes && next === '"') {
        current += '"';
        i += 1;
      } else {
        inQuotes = !inQuotes;
      }
    } else if (ch === "," && !inQuotes) {
      cells.push(current);
      current = "";
    } else {
      current += ch;
    }
  }
  cells.push(current);
  return cells;
};

export const parseDelimitedTable = (
  content: string,
  path: string
): ParsedTable => {
  const lines = content
    .split(/\r?\n/)
    .filter((line) => line.length > 0);
  if (lines.length === 0) return { headers: [], rows: [] };
  const delimiter = detectDelimiter(content, path);
  const splitRow =
    delimiter === "\t"
      ? (line: string) => line.split("\t")
      : (line: string) => parseCsvLine(line);
  const headers = splitRow(lines[0]);
  const rows = lines.slice(1).map(splitRow);
  return { headers, rows };
};

export const formatBytes = (bytes: number | null | undefined): string => {
  if (bytes == null || !Number.isFinite(bytes) || bytes < 0) return "";
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  if (bytes < 1024 * 1024 * 1024) {
    return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
  }
  return `${(bytes / (1024 * 1024 * 1024)).toFixed(2)} GB`;
};

export const formatDuration = (seconds: number | null | undefined): string => {
  if (seconds == null || !Number.isFinite(seconds) || seconds < 0) return "—";
  if (seconds < 60) return `${seconds.toFixed(1)}s`;
  const mins = Math.floor(seconds / 60);
  const remSec = Math.round(seconds % 60);
  if (mins < 60) return `${mins}m ${remSec}s`;
  const hrs = Math.floor(mins / 60);
  const remMin = mins % 60;
  return `${hrs}h ${remMin}m`;
};

const charDisplayUnits = (ch: string): number =>
  ch.charCodeAt(0) > 0x7f ? 1.8 : 1;

const stringDisplayUnits = (value: string): number => {
  let total = 0;
  for (const ch of value) total += charDisplayUnits(ch);
  return total;
};

const takePrefixByUnits = (value: string, budget: number): string => {
  let used = 0;
  let out = "";
  for (const ch of value) {
    const width = charDisplayUnits(ch);
    if (used + width > budget) break;
    out += ch;
    used += width;
  }
  return out;
};

const takeSuffixByUnits = (value: string, budget: number): string => {
  const chars = Array.from(value);
  let used = 0;
  let start = chars.length;
  for (let i = chars.length - 1; i >= 0; i -= 1) {
    const width = charDisplayUnits(chars[i]);
    if (used + width > budget) break;
    used += width;
    start = i;
  }
  return chars.slice(start).join("");
};

// Preserve prefix, distinguishing tail, and file extension inside compact badges.
export const middleTruncateFilename = (
  name: string,
  maxUnits = 20
): string => {
  if (maxUnits < 6 || stringDisplayUnits(name) <= maxUnits) return name;
  const dotIdx = name.lastIndexOf(".");
  const hasExt =
    dotIdx > 0 && dotIdx < name.length - 1 && name.length - dotIdx <= 10;
  const stem = hasExt ? name.slice(0, dotIdx) : name;
  const ext = hasExt ? name.slice(dotIdx) : "";
  const stemBudget = maxUnits - stringDisplayUnits(ext) - 1;
  if (stemBudget < 4) {
    const headBudget = Math.floor((maxUnits - 1) / 2);
    const tailBudget = maxUnits - 1 - headBudget;
    return `${takePrefixByUnits(name, headBudget)}…${takeSuffixByUnits(name, tailBudget)}`;
  }
  const tailBudget = Math.max(3, Math.ceil(stemBudget * 0.5));
  const headBudget = stemBudget - tailBudget;
  return `${takePrefixByUnits(stem, headBudget)}…${takeSuffixByUnits(stem, tailBudget)}${ext}`;
};

const SHARED_PREFIX_MIN_CHARS = 12;
const SHARED_REMAINDER_MIN_CHARS = 4;

// Strip a long shared delimiter-bounded filename prefix (e.g. sample IDs across run outputs)
// only when every stripped suffix remains readable and distinguishable.
export const computeSharedFilenamePrefix = (names: readonly string[]): string => {
  if (names.length < 2) return "";
  let lcp = names[0];
  for (let i = 1; i < names.length; i += 1) {
    const cur = names[i];
    let idx = 0;
    const limit = Math.min(lcp.length, cur.length);
    while (idx < limit && lcp[idx] === cur[idx]) idx += 1;
    lcp = lcp.slice(0, idx);
    if (lcp.length < SHARED_PREFIX_MIN_CHARS) return "";
  }
  const lastSep = Math.max(lcp.lastIndexOf("_"), lcp.lastIndexOf("-"));
  if (lastSep + 1 < SHARED_PREFIX_MIN_CHARS) return "";
  const candidate = lcp.slice(0, lastSep + 1);
  for (const name of names) {
    const rest = name.slice(candidate.length);
    if (rest.length < SHARED_REMAINDER_MIN_CHARS || !/[A-Za-z0-9]/.test(rest)) {
      return "";
    }
  }
  return candidate;
};
