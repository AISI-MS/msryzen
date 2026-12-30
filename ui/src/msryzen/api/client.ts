import type {
  FilePreviewResponse,
  FolderEntry,
  FolderListing,
  LineageGraph,
  PluginProbeStatus,
  SettingsUpdatePayload,
  SettingsView,
  ToolInstallProgress,
  Workspace,
  WorkspaceTreeNode,
} from "@/msryzen/types";
import {
  isRecord,
  parsePluginProbeList,
  parseSettingsView,
  parseWorkspaceTree,
  readString,
} from "@/msryzen/api/parsers";
import {
  ApiError,
  extractErrorMessage,
  normalizeBaseUrl,
  parseJsonSafe,
  toApiError,
} from "@/msryzen/api/http";

export { ApiError, normalizeBaseUrl };
export {
  deleteMcpServer,
  deleteUserSkill,
  fetchExtensionSkills,
  fetchMcpServers,
  refreshExtensionSkills,
  setMcpServerEnabled,
  testMcpServer,
  upsertMcpServer,
} from "@/msryzen/api/extensions-client";
export {
  cancelStudy,
  deleteSearchExperience,
  fetchSearchLibrary,
  fetchStudies,
  fetchStudy,
  restoreSearchExperience,
} from "@/msryzen/api/study-client";

export const DEFAULT_PREVIEW_MAX_BYTES = 200_000;

const parseFolderEntries = (raw: unknown): FolderEntry[] => {
  if (!Array.isArray(raw)) return [];
  const entries: FolderEntry[] = [];
  for (const item of raw) {
    if (!isRecord(item)) continue;
    if (typeof item.name === "string" && typeof item.path === "string") {
      entries.push({ name: item.name, path: item.path });
    }
  }
  return entries;
};

// Accepts both legacy `dirs` and canonical `folders` keys so the UI works across server versions.
export const parseFolderListing = (raw: unknown): FolderListing => {
  if (!isRecord(raw)) {
    throw new Error("Invalid folder listing payload");
  }
  const listRaw = Array.isArray(raw.folders) ? raw.folders : raw.dirs;
  const files = Array.isArray(raw.files)
    ? raw.files.filter((item): item is string => typeof item === "string")
    : [];
  return {
    path: readString(raw.path),
    parent: typeof raw.parent === "string" ? raw.parent : null,
    folders: parseFolderEntries(listRaw),
    files,
    files_truncated: Boolean(raw.files_truncated),
    is_virtual_root: Boolean(raw.is_virtual_root),
  };
};

export const fetchWorkspaces = async (
  deploymentUrl: string
): Promise<Workspace[]> => {
  const baseUrl = normalizeBaseUrl(deploymentUrl);
  const res = await fetch(`${baseUrl}/workspaces`);
  const body = await parseJsonSafe(res);
  if (!res.ok) throw toApiError(body, res.status);
  return Array.isArray(body) ? (body as Workspace[]) : [];
};

export type CreateWorkspaceResult = {
  ok: boolean;
  status: number;
  id?: string;
  errorCode?: string;
  message?: string;
};

export const createWorkspace = async (
  deploymentUrl: string,
  path: string
): Promise<CreateWorkspaceResult> => {
  const baseUrl = normalizeBaseUrl(deploymentUrl);
  const res = await fetch(`${baseUrl}/workspaces`, {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify({ path }),
  });
  const body = await parseJsonSafe(res);
  const record = isRecord(body) ? body : {};
  const id = typeof record.id === "string" ? record.id : undefined;
  const errorCode =
    typeof record.error_code === "string" ? record.error_code : undefined;
  const message =
    typeof record.message === "string" ? record.message : undefined;
  return {
    ok: res.ok || errorCode === "WORKSPACE_EXISTS",
    status: res.status,
    id,
    errorCode,
    message,
  };
};

export type DeleteWorkspaceResult = {
  ok: boolean;
  status: number;
  message?: string;
};

export const deleteWorkspace = async (
  deploymentUrl: string,
  id: string
): Promise<DeleteWorkspaceResult> => {
  const baseUrl = normalizeBaseUrl(deploymentUrl);
  const res = await fetch(
    `${baseUrl}/workspaces/${encodeURIComponent(id)}`,
    { method: "DELETE" }
  );
  if (res.ok) return { ok: true, status: res.status };
  const body = await parseJsonSafe(res);
  return {
    ok: false,
    status: res.status,
    message: extractErrorMessage(body, res.status),
  };
};

export const fetchFolderListing = async (
  deploymentUrl: string,
  path: string | null
): Promise<FolderListing> => {
  const baseUrl = normalizeBaseUrl(deploymentUrl);
  // Preserve empty string "" so Windows requests the virtual drive-root listing (?path=).
  const query = path !== null ? `?path=${encodeURIComponent(path)}` : "";
  const res = await fetch(`${baseUrl}/folders${query}`);
  const body = await parseJsonSafe(res);
  if (!res.ok) throw toApiError(body, res.status);
  return parseFolderListing(body);
};

export const fetchLineage = async (
  deploymentUrl: string,
  workspaceId: string,
  threadId?: string | null
): Promise<LineageGraph> => {
  const baseUrl = normalizeBaseUrl(deploymentUrl);
  const threadQuery = threadId
    ? `&thread_id=${encodeURIComponent(threadId)}`
    : "";
  const url = `${baseUrl}/runs/lineage?workspace_id=${encodeURIComponent(workspaceId)}${threadQuery}`;
  const res = await fetch(url, { cache: "no-store" });
  const body = await parseJsonSafe(res);
  if (!res.ok) throw toApiError(body, res.status);
  return body as LineageGraph;
};

export const fetchLineageGraph = fetchLineage;

export const cancelRun = async (
  deploymentUrl: string,
  workspaceId: string,
  runId: string
): Promise<Record<string, unknown>> => {
  const baseUrl = normalizeBaseUrl(deploymentUrl);
  const url =
    `${baseUrl}/runs/${encodeURIComponent(runId)}/cancel` +
    `?workspace_id=${encodeURIComponent(workspaceId)}`;
  const res = await fetch(url, {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify({ workspace_id: workspaceId }),
  });
  const body = await parseJsonSafe(res);
  if (!res.ok) throw toApiError(body, res.status);
  return isRecord(body) ? body : {};
};

export const fetchFilePreview = async (
  deploymentUrl: string,
  workspaceId: string | null,
  path: string,
  maxBytes = DEFAULT_PREVIEW_MAX_BYTES
): Promise<FilePreviewResponse> => {
  const baseUrl = normalizeBaseUrl(deploymentUrl);
  const url =
    `${baseUrl}/files?workspace_id=${encodeURIComponent(workspaceId ?? "")}` +
    `&path=${encodeURIComponent(path)}&mode=preview&max_bytes=${maxBytes}`;
  const res = await fetch(url, { cache: "no-store" });
  const body = await parseJsonSafe(res);
  if (!res.ok) throw toApiError(body, res.status);
  return body as FilePreviewResponse;
};

export const buildFileDownloadUrl = (
  deploymentUrl: string,
  workspaceId: string,
  path: string
): string => {
  const baseUrl = normalizeBaseUrl(deploymentUrl);
  return (
    `${baseUrl}/files?workspace_id=${encodeURIComponent(workspaceId)}` +
    `&path=${encodeURIComponent(path)}&mode=download`
  );
};

// Encodes each path segment individually so nested report paths keep their slashes.
export const buildHtmlPreviewUrl = (
  deploymentUrl: string,
  workspaceId: string,
  relPath: string
): string => {
  const baseUrl = normalizeBaseUrl(deploymentUrl);
  const normalizedRel = relPath.replace(/\\/g, "/").replace(/^\/+/, "");
  const encodedRel = normalizedRel
    .split("/")
    .filter((segment) => segment.length > 0)
    .map((segment) => encodeURIComponent(segment))
    .join("/");
  return `${baseUrl}/files/html/${encodeURIComponent(workspaceId)}/${encodedRel}`;
};

export const fetchWorkspaceTree = async (
  deploymentUrl: string,
  workspaceId: string,
  path?: string
): Promise<WorkspaceTreeNode[]> => {
  const baseUrl = normalizeBaseUrl(deploymentUrl);
  const pathQuery = path ? `&path=${encodeURIComponent(path)}` : "";
  const url = `${baseUrl}/files/tree?workspace_id=${encodeURIComponent(workspaceId)}${pathQuery}`;
  const res = await fetch(url, { cache: "no-store" });
  const body = await parseJsonSafe(res);
  if (!res.ok) throw toApiError(body, res.status);
  return parseWorkspaceTree(body);
};

export const fetchSettings = async (
  deploymentUrl: string
): Promise<SettingsView> => {
  const baseUrl = normalizeBaseUrl(deploymentUrl);
  const res = await fetch(`${baseUrl}/settings`, { cache: "no-store" });
  const body = await parseJsonSafe(res);
  if (!res.ok) throw toApiError(body, res.status);
  return parseSettingsView(body);
};

export const updateSettings = async (
  deploymentUrl: string,
  payload: SettingsUpdatePayload
): Promise<SettingsView> => {
  const baseUrl = normalizeBaseUrl(deploymentUrl);
  const res = await fetch(`${baseUrl}/settings`, {
    method: "PUT",
    headers: { "content-type": "application/json" },
    body: JSON.stringify(payload),
  });
  const body = await parseJsonSafe(res);
  if (!res.ok) throw toApiError(body, res.status);
  return parseSettingsView(body);
};

export const refreshTools = async (
  deploymentUrl: string
): Promise<PluginProbeStatus[]> => {
  const baseUrl = normalizeBaseUrl(deploymentUrl);
  const res = await fetch(`${baseUrl}/settings/refresh-tools`, {
    method: "POST",
  });
  const body = await parseJsonSafe(res);
  if (!res.ok) throw toApiError(body, res.status);
  return parsePluginProbeList(body);
};

const parseProgressLine = (line: string): Record<string, unknown> | null => {
  const trimmed = line.trim();
  if (!trimmed) return null;
  try {
    const parsed: unknown = JSON.parse(trimmed);
    if (typeof parsed === "object" && parsed !== null && !Array.isArray(parsed)) {
      return parsed as Record<string, unknown>;
    }
  } catch {
    // Ignore malformed chunk line and continue reading remaining stream.
  }
  return null;
};

const toProgressEvent = (ev: Record<string, unknown>): ToolInstallProgress => {
  const rawPhase = String(ev.phase ?? "downloading");
  const validPhase =
    rawPhase === "verifying" ||
    rawPhase === "extracting" ||
    rawPhase === "done" ||
    rawPhase === "error"
      ? rawPhase
      : "downloading";
  const downloaded =
    typeof ev.downloaded_bytes === "number" ? ev.downloaded_bytes : 0;
  const total = typeof ev.total_bytes === "number" ? ev.total_bytes : null;
  const percent = typeof ev.percent === "number" ? ev.percent : null;
  return {
    phase: validPhase,
    downloaded_bytes: downloaded,
    total_bytes: total,
    percent,
    message: typeof ev.message === "string" ? ev.message : undefined,
    error_code: typeof ev.error_code === "string" ? ev.error_code : null,
  };
};

export const installTool = async (
  deploymentUrl: string,
  pluginId: string,
  onProgress?: (progress: ToolInstallProgress) => void
): Promise<PluginProbeStatus[]> => {
  const baseUrl = normalizeBaseUrl(deploymentUrl);
  const res = await fetch(
    `${baseUrl}/settings/tools/${encodeURIComponent(pluginId)}/install`,
    {
      method: "POST",
      headers: { accept: "application/x-ndjson, application/json" },
    }
  );
  const contentType = res.headers.get("content-type") ?? "";
  if (!contentType.includes("application/x-ndjson") || !res.body) {
    const body = await parseJsonSafe(res);
    if (!res.ok) throw toApiError(body, res.status);
    return parsePluginProbeList(body);
  }
  const reader = res.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  let finalTools: PluginProbeStatus[] | null = null;
  const handleLine = (line: string) => {
    const ev = parseProgressLine(line);
    if (!ev) return;
    if (ev.phase === "error") {
      throw toApiError(ev, 500);
    }
    onProgress?.(toProgressEvent(ev));
    if (ev.phase === "done") {
      finalTools = parsePluginProbeList(ev);
    }
  };
  for (;;) {
    const { done, value } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });
    const lines = buffer.split("\n");
    buffer = lines.pop() ?? "";
    for (const line of lines) handleLine(line);
  }
  if (buffer.trim()) handleLine(buffer);
  if (finalTools === null) {
    throw new Error("Tool install stream ended before completion.");
  }
  return finalTools;
};

export const deleteUserPlugin = async (
  deploymentUrl: string,
  pluginId: string
): Promise<void> => {
  const baseUrl = normalizeBaseUrl(deploymentUrl);
  const res = await fetch(
    `${baseUrl}/user-plugins/${encodeURIComponent(pluginId)}`,
    { method: "DELETE" }
  );
  if (res.ok) return;
  const body = await parseJsonSafe(res);
  throw toApiError(body, res.status);
};
