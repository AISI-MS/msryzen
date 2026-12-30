import type {
  SearchExperienceEntry,
  SearchLibraryOverview,
  StudyRecord,
} from "@/msryzen/types";
import {
  normalizeBaseUrl,
  parseJsonSafe,
  toApiError,
} from "@/msryzen/api/http";
import {
  parseSearchExperienceEntry,
  parseSearchLibraryOverview,
  parseStudyList,
  parseStudyRecord,
} from "@/msryzen/api/study-parsers";

export const fetchStudies = async (
  deploymentUrl: string,
  workspaceId: string,
  threadId?: string | null
): Promise<StudyRecord[]> => {
  const baseUrl = normalizeBaseUrl(deploymentUrl);
  const threadQuery = threadId
    ? `&thread_id=${encodeURIComponent(threadId)}`
    : "";
  const url = `${baseUrl}/studies?workspace_id=${encodeURIComponent(workspaceId)}${threadQuery}`;
  const res = await fetch(url, { cache: "no-store" });
  const body = await parseJsonSafe(res);
  if (!res.ok) throw toApiError(body, res.status);
  return parseStudyList(body);
};

export const fetchStudy = async (
  deploymentUrl: string,
  workspaceId: string,
  studyId: string
): Promise<StudyRecord> => {
  const baseUrl = normalizeBaseUrl(deploymentUrl);
  const url =
    `${baseUrl}/studies/${encodeURIComponent(studyId)}` +
    `?workspace_id=${encodeURIComponent(workspaceId)}`;
  const res = await fetch(url, { cache: "no-store" });
  const body = await parseJsonSafe(res);
  if (!res.ok) throw toApiError(body, res.status);
  return parseStudyRecord(body);
};

export const cancelStudy = async (
  deploymentUrl: string,
  workspaceId: string,
  studyId: string
): Promise<StudyRecord> => {
  const baseUrl = normalizeBaseUrl(deploymentUrl);
  const url =
    `${baseUrl}/studies/${encodeURIComponent(studyId)}/cancel` +
    `?workspace_id=${encodeURIComponent(workspaceId)}`;
  const res = await fetch(url, { method: "POST" });
  const body = await parseJsonSafe(res);
  if (!res.ok) throw toApiError(body, res.status);
  return parseStudyRecord(body);
};

export const fetchSearchLibrary = async (
  deploymentUrl: string
): Promise<SearchLibraryOverview> => {
  const baseUrl = normalizeBaseUrl(deploymentUrl);
  const res = await fetch(`${baseUrl}/search-library`, { cache: "no-store" });
  const body = await parseJsonSafe(res);
  if (!res.ok) throw toApiError(body, res.status);
  return parseSearchLibraryOverview(body);
};

export const deleteSearchExperience = async (
  deploymentUrl: string,
  entryId: string
): Promise<void> => {
  const baseUrl = normalizeBaseUrl(deploymentUrl);
  const res = await fetch(
    `${baseUrl}/search-library/${encodeURIComponent(entryId)}`,
    { method: "DELETE" }
  );
  if (res.ok) return;
  const body = await parseJsonSafe(res);
  throw toApiError(body, res.status);
};

export const restoreSearchExperience = async (
  deploymentUrl: string,
  entryId: string
): Promise<SearchExperienceEntry> => {
  const baseUrl = normalizeBaseUrl(deploymentUrl);
  const res = await fetch(
    `${baseUrl}/search-library/${encodeURIComponent(entryId)}/restore`,
    { method: "POST" }
  );
  const body = await parseJsonSafe(res);
  if (!res.ok) throw toApiError(body, res.status);
  return parseSearchExperienceEntry(body);
};
