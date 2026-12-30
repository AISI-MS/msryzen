/** Generic safe HTTP(S) link parsing, Markdown URL extraction, and structured MCP link enrichment. */

export type WebLinkViewAction = {
  label: string;
  url: string;
};

export type WebLinkPreviewItem = {
  url: string;
  title: string;
  subtitle: string;
  badges: string[];
  views: WebLinkViewAction[];
};

const TRAILING_PUNCT_RE = /[.,;:!?)'"`\]。，；：！？）】》]+$/;
const TRAILING_HEX_HASH_RE = /-[0-9a-f]{8,16}$/i;
const MAX_VIEW_CHIPS = 6;
const MAX_LIST_TOOL_LINKS = 3;

const isRecord = (value: unknown): value is Record<string, unknown> =>
  typeof value === "object" && value !== null && !Array.isArray(value);

const readNonEmptyString = (value: unknown): string | null =>
  typeof value === "string" && value.trim().length > 0 ? value.trim() : null;

export const isSafeHttpUrl = (raw: string | null | undefined): boolean => {
  if (!raw) return false;
  const trimmed = raw.trim();
  if (!trimmed || /\s/.test(trimmed)) return false;
  try {
    const parsed = new URL(trimmed);
    return (
      (parsed.protocol === "http:" || parsed.protocol === "https:") &&
      !parsed.username &&
      !parsed.password
    );
  } catch {
    return false;
  }
};

const LOOPBACK_HOSTS = new Set(["127.0.0.1", "localhost", "[::1]"]);

export const decodeUrlPathname = (raw: string): string | null => {
  try {
    return decodeURIComponent(new URL(raw).pathname).toLowerCase();
  } catch {
    return null;
  }
};

export const isAppFilesHttpUrl = (
  raw: string,
  deploymentUrl?: string | null
): boolean => {
  if (!isSafeHttpUrl(raw)) return false;
  try {
    const parsed = new URL(raw);
    const decodedPath = decodeUrlPathname(raw);
    if (decodedPath === null) return true;
    if (decodedPath !== "/files" && !decodedPath.startsWith("/files/")) {
      return false;
    }
    const candidateOrigins = new Set<string>();
    const candidateLoopbackPorts = new Set<string>();
    const registerOrigin = (originUrl: string) => {
      try {
        const u = new URL(originUrl);
        candidateOrigins.add(u.origin);
        if (LOOPBACK_HOSTS.has(u.hostname.toLowerCase())) {
          candidateLoopbackPorts.add(u.port || (u.protocol === "https:" ? "443" : "80"));
        }
      } catch {
        // Ignore malformed origin.
      }
    };
    if (deploymentUrl) registerOrigin(deploymentUrl);
    if (typeof window !== "undefined" && window.location?.origin) {
      registerOrigin(window.location.origin);
    }
    if (candidateOrigins.has(parsed.origin)) return true;
    if (LOOPBACK_HOSTS.has(parsed.hostname.toLowerCase())) {
      const port = parsed.port || (parsed.protocol === "https:" ? "443" : "80");
      return candidateLoopbackPorts.has(port);
    }
    return false;
  } catch {
    return false;
  }
};

export const normalizeHttpUrl = (raw: string): string | null => {
  const cleaned = raw.trim().replace(TRAILING_PUNCT_RE, "");
  if (!isSafeHttpUrl(cleaned)) return null;
  try {
    return new URL(cleaned).toString().replace(/\/$/, "");
  } catch {
    return null;
  }
};

const humanizeSlug = (raw: string): string => {
  const stripped = raw.replace(TRAILING_HEX_HASH_RE, "");
  return stripped.length >= 2 ? stripped : raw;
};

export const formatWebUrlDisplay = (
  url: string
): { host: string; pathLabel: string; shortTitle: string } => {
  try {
    const parsed = new URL(url);
    const host = parsed.host;
    const rawPath = `${parsed.pathname}${parsed.search}`.replace(/\/+$/, "");
    const pathLabel = rawPath && rawPath !== "/" ? rawPath : "/";
    const segments = parsed.pathname.split("/").filter(Boolean);
    const lastSeg = segments[segments.length - 1] ?? "";
    const shortTitle = lastSeg ? humanizeSlug(decodeURIComponent(lastSeg)) : host;
    return { host, pathLabel, shortTitle };
  } catch {
    return { host: url, pathLabel: "", shortTitle: url };
  }
};

const buildFallbackWebItem = (
  url: string,
  explicitTitle?: string | null
): WebLinkPreviewItem => {
  const { host, pathLabel, shortTitle } = formatWebUrlDisplay(url);
  const cleanTitle = explicitTitle?.trim();
  const title =
    cleanTitle && cleanTitle !== url && !isSafeHttpUrl(cleanTitle)
      ? cleanTitle
      : shortTitle;
  const subtitle = pathLabel && pathLabel !== "/" ? `${host}${pathLabel}` : host;
  return { url, title, subtitle, badges: [], views: [] };
};

const parseViewsArray = (raw: unknown): WebLinkViewAction[] => {
  if (!Array.isArray(raw)) return [];
  const seen = new Set<string>();
  const views: WebLinkViewAction[] = [];
  for (const entry of raw) {
    if (!isRecord(entry) || entry.available === false) continue;
    const rawUrl = readNonEmptyString(entry.url ?? entry.href ?? entry.link);
    const url = rawUrl ? normalizeHttpUrl(rawUrl) : null;
    if (!url || seen.has(url)) continue;
    const label =
      readNonEmptyString(entry.label ?? entry.title ?? entry.view ?? entry.name) ??
      formatWebUrlDisplay(url).shortTitle;
    seen.add(url);
    views.push({ label, url });
    if (views.length >= MAX_VIEW_CHIPS) break;
  }
  return views;
};

const extractRecordBadges = (rec: Record<string, unknown>): string[] => {
  const badges: string[] = [];
  for (const key of ["import_type", "view", "status", "kind"] as const) {
    const val = readNonEmptyString(rec[key]);
    if (val && !badges.includes(val) && badges.length < 3) {
      badges.push(val);
    }
  }
  return badges;
};

const pickFirstString = (
  rec: Record<string, unknown>,
  keys: readonly string[]
): string | null => {
  for (const key of keys) {
    const val = readNonEmptyString(rec[key]);
    if (val) return val;
  }
  return null;
};

const buildItemFromStructuredRecord = (
  rec: Record<string, unknown>
): WebLinkPreviewItem | null => {
  const rawUrl = pickFirstString(rec, ["url", "uri", "href", "link"]);
  const url = rawUrl ? normalizeHttpUrl(rawUrl) : null;
  if (!url) return null;

  const { host, pathLabel, shortTitle } = formatWebUrlDisplay(url);
  const explicitName = pickFirstString(rec, ["title", "name", "dataset_name"]);
  const slugFallback = readNonEmptyString(rec.slug);
  const title =
    explicitName ?? (slugFallback ? humanizeSlug(slugFallback) : shortTitle);
  const desc = readNonEmptyString(rec.description);
  const fallbackSub = pathLabel && pathLabel !== "/" ? `${host}${pathLabel}` : host;

  return {
    url,
    title,
    subtitle: desc ?? fallbackSub,
    badges: extractRecordBadges(rec),
    views: parseViewsArray(rec.views),
  };
};

const tryParseJson = (raw: string): unknown => {
  const trimmed = raw.trim();
  if (!trimmed.startsWith("{") && !trimmed.startsWith("[")) return null;
  try {
    return JSON.parse(trimmed);
  } catch {
    return null;
  }
};

const pushUniqueItem = (
  item: WebLinkPreviewItem | null,
  out: WebLinkPreviewItem[],
  seen: Set<string>,
  limit?: number
): void => {
  if (!item || seen.has(item.url)) return;
  if (limit !== undefined && out.length >= limit) return;
  seen.add(item.url);
  out.push(item);
};

const collectStructuredArray = (
  blocks: readonly unknown[],
  out: WebLinkPreviewItem[],
  seen: Set<string>
): void => {
  for (const block of blocks) {
    if (!isRecord(block)) continue;
    if (block.type === "resource_link") {
      pushUniqueItem(buildItemFromStructuredRecord(block), out, seen);
      continue;
    }
    if (block.type === "text" && typeof block.text === "string") {
      const inner = tryParseJson(block.text);
      if (inner !== null) collectStructuredFromParsed(inner, out, seen);
      continue;
    }
    pushUniqueItem(
      buildItemFromStructuredRecord(block),
      out,
      seen,
      MAX_LIST_TOOL_LINKS
    );
  }
};

const collectStructuredFromParsed = (
  parsed: unknown,
  out: WebLinkPreviewItem[],
  seen: Set<string>
): void => {
  if (Array.isArray(parsed)) {
    collectStructuredArray(parsed, out, seen);
    return;
  }
  if (!isRecord(parsed)) return;
  pushUniqueItem(buildItemFromStructuredRecord(parsed), out, seen);
  for (const listKey of ["datasets", "items", "links"] as const) {
    const nested = parsed[listKey];
    if (Array.isArray(nested) && nested.length <= MAX_LIST_TOOL_LINKS) {
      collectStructuredArray(nested, out, seen);
    }
  }
};

const extractToolContentString = (content: unknown): string | null => {
  if (typeof content === "string") return content;
  if (Array.isArray(content)) return JSON.stringify(content);
  if (isRecord(content)) return JSON.stringify(content);
  return null;
};

// Parses structured links from any MCP or JSON tool output without extra network requests.
export const extractStructuredToolLinks = (
  rawResult: unknown
): WebLinkPreviewItem[] => {
  const asText = extractToolContentString(rawResult);
  if (!asText) return [];
  const parsed = tryParseJson(asText);
  if (parsed === null) return [];
  const out: WebLinkPreviewItem[] = [];
  collectStructuredFromParsed(parsed, out, new Set());
  return out;
};

const pickBetterTitle = (a: string, b: string): string => {
  const aHasHash = TRAILING_HEX_HASH_RE.test(a);
  const bHasHash = TRAILING_HEX_HASH_RE.test(b);
  if (aHasHash !== bHasHash) return aHasHash ? b : a;
  return b.length > 0 && b.length <= a.length ? b : a;
};

const mergeWebItems = (
  base: WebLinkPreviewItem,
  incoming: WebLinkPreviewItem
): WebLinkPreviewItem => {
  const mergedViews = [...base.views];
  const seenViews = new Set(mergedViews.map((v) => v.url));
  for (const v of incoming.views) {
    if (!seenViews.has(v.url) && mergedViews.length < MAX_VIEW_CHIPS) {
      seenViews.add(v.url);
      mergedViews.push(v);
    }
  }
  const mergedBadges = Array.from(new Set([...base.badges, ...incoming.badges])).slice(0, 3);
  return {
    url: base.url,
    title: pickBetterTitle(base.title, incoming.title),
    subtitle: incoming.subtitle || base.subtitle,
    badges: mergedBadges,
    views: mergedViews,
  };
};

const registerStructuredItem = (
  byUrl: Map<string, WebLinkPreviewItem>,
  item: WebLinkPreviewItem
): void => {
  const prev = byUrl.get(item.url);
  byUrl.set(item.url, prev ? mergeWebItems(prev, item) : item);
  for (const view of item.views) {
    if (byUrl.has(view.url)) continue;
    byUrl.set(view.url, {
      url: view.url,
      title: `${item.title} · ${view.label}`,
      subtitle: item.subtitle,
      badges: item.badges,
      views: item.views,
    });
  }
};

// Scans thread tool messages once to build a URL -> structured metadata lookup map.
export const collectThreadStructuredLinks = (
  messages: readonly unknown[]
): ReadonlyMap<string, WebLinkPreviewItem> => {
  const byUrl = new Map<string, WebLinkPreviewItem>();
  for (const msg of messages) {
    if (!isRecord(msg) || msg.type !== "tool") continue;
    for (const item of extractStructuredToolLinks(msg.content)) {
      registerStructuredItem(byUrl, item);
    }
  }
  return byUrl;
};

export const resolveWebLinkItem = (
  rawUrl: string,
  explicitLabel?: string | null,
  toolLinks?: ReadonlyMap<string, WebLinkPreviewItem>
): WebLinkPreviewItem | null => {
  const normalized = normalizeHttpUrl(rawUrl);
  if (!normalized) return null;
  const enriched = toolLinks?.get(normalized);
  if (enriched) return enriched;
  return buildFallbackWebItem(normalized, explicitLabel);
};

type HastLikeNode = {
  type?: string;
  tagName?: string;
  value?: string;
  properties?: Record<string, unknown>;
  children?: HastLikeNode[];
};

const extractHastText = (node: HastLikeNode): string => {
  if (node.type === "text") return typeof node.value === "string" ? node.value : "";
  if (!Array.isArray(node.children)) return "";
  return node.children.map(extractHastText).join("");
};

// Detects a Markdown paragraph whose sole non-whitespace content is one safe HTTP(S) URL
// (bare autolink, [label](url), or inline-code `url`) so it can render in-place as a card.
export const extractStandaloneParagraphUrl = (
  node: unknown
): { url: string; label?: string } | null => {
  if (!isRecord(node) || !Array.isArray(node.children)) return null;
  const significant = (node.children as HastLikeNode[]).filter(
    (child) => !(child.type === "text" && (!child.value || !child.value.trim()))
  );
  if (significant.length !== 1) return null;
  const only = significant[0];
  if (only.type !== "element") return null;
  if (only.tagName === "a") {
    const href = readNonEmptyString(only.properties?.href);
    const url = href ? normalizeHttpUrl(href) : null;
    if (!url) return null;
    const label = extractHastText(only).trim();
    return { url, label: label || undefined };
  }
  if (only.tagName === "code") {
    const text = extractHastText(only).trim();
    const url = normalizeHttpUrl(text);
    return url ? { url } : null;
  }
  return null;
};
