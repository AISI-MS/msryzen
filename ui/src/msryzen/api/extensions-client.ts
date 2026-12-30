import type {
  ExtensionSkillsOverview,
  McpServersOverview,
  McpServerUpsertPayload,
  McpServerView,
  McpTestResult,
} from "@/msryzen/types";
import {
  parseExtensionSkillsOverview,
  parseMcpServersOverview,
  parseMcpServerView,
  parseMcpTestResult,
} from "@/msryzen/api/extension-parsers";
import {
  normalizeBaseUrl,
  parseJsonSafe,
  toApiError,
} from "@/msryzen/api/http";

export const fetchMcpServers = async (
  deploymentUrl: string
): Promise<McpServersOverview> => {
  const baseUrl = normalizeBaseUrl(deploymentUrl);
  const res = await fetch(`${baseUrl}/extensions/mcp`, { cache: "no-store" });
  const body = await parseJsonSafe(res);
  if (!res.ok) throw toApiError(body, res.status);
  return parseMcpServersOverview(body);
};

export const upsertMcpServer = async (
  deploymentUrl: string,
  name: string,
  payload: McpServerUpsertPayload
): Promise<McpServerView> => {
  const baseUrl = normalizeBaseUrl(deploymentUrl);
  const res = await fetch(
    `${baseUrl}/extensions/mcp/${encodeURIComponent(name)}`,
    {
      method: "PUT",
      headers: { "content-type": "application/json" },
      body: JSON.stringify(payload),
    }
  );
  const body = await parseJsonSafe(res);
  if (!res.ok) throw toApiError(body, res.status);
  return parseMcpServerView(body);
};

export const setMcpServerEnabled = async (
  deploymentUrl: string,
  name: string,
  enabled: boolean
): Promise<McpServerView> => {
  const baseUrl = normalizeBaseUrl(deploymentUrl);
  const res = await fetch(
    `${baseUrl}/extensions/mcp/${encodeURIComponent(name)}/enabled`,
    {
      method: "PATCH",
      headers: { "content-type": "application/json" },
      body: JSON.stringify({ enabled }),
    }
  );
  const body = await parseJsonSafe(res);
  if (!res.ok) throw toApiError(body, res.status);
  return parseMcpServerView(body);
};

export const testMcpServer = async (
  deploymentUrl: string,
  name: string,
  payload?: McpServerUpsertPayload
): Promise<McpTestResult> => {
  const baseUrl = normalizeBaseUrl(deploymentUrl);
  const res = await fetch(
    `${baseUrl}/extensions/mcp/${encodeURIComponent(name)}/test`,
    {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify(payload ?? {}),
    }
  );
  const body = await parseJsonSafe(res);
  if (!res.ok) throw toApiError(body, res.status);
  return parseMcpTestResult(body);
};

export const deleteMcpServer = async (
  deploymentUrl: string,
  name: string
): Promise<void> => {
  const baseUrl = normalizeBaseUrl(deploymentUrl);
  const res = await fetch(
    `${baseUrl}/extensions/mcp/${encodeURIComponent(name)}`,
    { method: "DELETE" }
  );
  if (res.ok) return;
  const body = await parseJsonSafe(res);
  throw toApiError(body, res.status);
};

export const fetchExtensionSkills = async (
  deploymentUrl: string
): Promise<ExtensionSkillsOverview> => {
  const baseUrl = normalizeBaseUrl(deploymentUrl);
  const res = await fetch(`${baseUrl}/extensions/skills`, {
    cache: "no-store",
  });
  const body = await parseJsonSafe(res);
  if (!res.ok) throw toApiError(body, res.status);
  return parseExtensionSkillsOverview(body);
};

export const refreshExtensionSkills = async (
  deploymentUrl: string
): Promise<ExtensionSkillsOverview> => {
  const baseUrl = normalizeBaseUrl(deploymentUrl);
  const res = await fetch(`${baseUrl}/extensions/skills/refresh`, {
    method: "POST",
  });
  const body = await parseJsonSafe(res);
  if (!res.ok) throw toApiError(body, res.status);
  return parseExtensionSkillsOverview(body);
};

export const deleteUserSkill = async (
  deploymentUrl: string,
  name: string
): Promise<void> => {
  const baseUrl = normalizeBaseUrl(deploymentUrl);
  const res = await fetch(
    `${baseUrl}/extensions/skills/${encodeURIComponent(name)}`,
    { method: "DELETE" }
  );
  if (res.ok) return;
  const body = await parseJsonSafe(res);
  throw toApiError(body, res.status);
};
