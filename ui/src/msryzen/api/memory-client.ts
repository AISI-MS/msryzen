import { normalizeBaseUrl, parseJsonSafe, toApiError } from "@/msryzen/api/http";
import { isRecord } from "@/msryzen/api/parsers";

export type PreferencesMemoryPayload = {
  path: string;
  content: string;
  exists: boolean;
  max_bytes: number;
};

const parsePreferencesPayload = (body: unknown): PreferencesMemoryPayload => {
  if (!isRecord(body)) {
    return {
      path: "/memories/AGENTS.md",
      content: "",
      exists: false,
      max_bytes: 8192,
    };
  }
  return {
    path: typeof body.path === "string" ? body.path : "/memories/AGENTS.md",
    content: typeof body.content === "string" ? body.content : "",
    exists: Boolean(body.exists),
    max_bytes:
      typeof body.max_bytes === "number" && body.max_bytes > 0
        ? body.max_bytes
        : 8192,
  };
};

export const fetchPreferencesMemory = async (
  deploymentUrl: string
): Promise<PreferencesMemoryPayload> => {
  const res = await fetch(
    `${normalizeBaseUrl(deploymentUrl)}/memory/preferences`,
    { method: "GET" }
  );
  const body = await parseJsonSafe(res);
  if (!res.ok) throw toApiError(body, res.status);
  return parsePreferencesPayload(body);
};

export const savePreferencesMemory = async (
  deploymentUrl: string,
  content: string
): Promise<PreferencesMemoryPayload> => {
  const res = await fetch(
    `${normalizeBaseUrl(deploymentUrl)}/memory/preferences`,
    {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ content }),
    }
  );
  const body = await parseJsonSafe(res);
  if (!res.ok) throw toApiError(body, res.status);
  return parsePreferencesPayload(body);
};
