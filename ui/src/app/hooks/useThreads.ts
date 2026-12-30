import useSWRInfinite from "swr/infinite";
import type { Client, Thread } from "@langchain/langgraph-sdk";
import { getConfig } from "@/lib/config";
import { normalizeBaseUrl } from "@/msryzen/api/client";
import { useClient } from "@/providers/ClientProvider";

export interface ThreadItem {
  id: string;
  updatedAt: Date;
  status: Thread["status"];
  title: string;
  description: string;
  assistantId?: string;
  workspaceId?: string;
}

type RawThreadRow = {
  thread_id: string;
  updated_at: string;
  status: Thread["status"];
  metadata?: Record<string, unknown> | null;
  extracted?: Record<string, unknown> | null;
  values?: unknown;
};

type SearchThreadsParams = {
  client: Client;
  deploymentUrl: string;
  apiKey: string;
  assistantId: string;
  status?: Thread["status"];
  pageIndex: number;
  pageSize: number;
};

const DEFAULT_PAGE_SIZE = 20;
const TITLE_PREVIEW_CHARS = 50;
const UUID_RE =
  /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

const isRecord = (value: unknown): value is Record<string, unknown> =>
  typeof value === "object" && value !== null;

const extractMessageText = (content: unknown): string => {
  if (typeof content === "string") return content;
  if (!Array.isArray(content)) return "";
  for (const part of content) {
    if (isRecord(part) && typeof part.text === "string" && part.text) {
      return part.text;
    }
  }
  return "";
};

const formatTitleSnippet = (raw: string): string => {
  const compact = raw.replace(/\s+/g, " ").trim();
  if (!compact) return "";
  if (compact.length <= TITLE_PREVIEW_CHARS) return compact;
  return `${compact.slice(0, TITLE_PREVIEW_CHARS)}...`;
};

const extractThreadTitleAndDescription = (
  thread: RawThreadRow
): { title: string; description: string } => {
  const metaTitle =
    isRecord(thread.metadata) && typeof thread.metadata.title === "string"
      ? thread.metadata.title.trim()
      : "";
  let title = metaTitle || "Untitled Thread";
  let description = "";

  try {
    if (!metaTitle && isRecord(thread.extracted)) {
      const firstMsg = thread.extracted.first_msg;
      if (isRecord(firstMsg) && firstMsg.type === "human") {
        const snippet = formatTitleSnippet(extractMessageText(firstMsg.content));
        if (snippet) title = snippet;
      }
    }
    if (isRecord(thread.values) && Array.isArray(thread.values.messages)) {
      const messages = thread.values.messages.filter(isRecord);
      if (title === "Untitled Thread") {
        const firstHuman = messages.find((m) => m.type === "human");
        const snippet = firstHuman
          ? formatTitleSnippet(extractMessageText(firstHuman.content))
          : "";
        if (snippet) title = snippet;
      }
      const firstAi = messages.find((m) => m.type === "ai");
      if (firstAi) {
        description = extractMessageText(firstAi.content).slice(0, 100);
      }
    }
  } catch {
    title = `Thread ${thread.thread_id.slice(0, 8)}`;
  }

  return { title, description };
};

const fetchProjectedThreads = async (
  params: SearchThreadsParams
): Promise<RawThreadRow[]> => {
  const {
    client,
    deploymentUrl,
    apiKey,
    assistantId,
    status,
    pageIndex,
    pageSize,
  } = params;
  const isUUID = UUID_RE.test(assistantId);
  const metadata = isUUID ? { assistant_id: assistantId } : undefined;
  const headers: Record<string, string> = {
    "Content-Type": "application/json",
  };
  if (apiKey) headers["x-api-key"] = apiKey;

  const body: Record<string, unknown> = {
    limit: pageSize,
    offset: pageIndex * pageSize,
    sort_by: "updated_at",
    sort_order: "desc",
    select: ["thread_id", "updated_at", "status", "metadata"],
    extract: { first_msg: "values.messages[0]" },
  };
  if (status) body.status = status;
  if (metadata) body.metadata = metadata;

  const res = await fetch(`${normalizeBaseUrl(deploymentUrl)}/threads/search`, {
    method: "POST",
    headers,
    body: JSON.stringify(body),
  });

  if (res.ok) {
    const data: unknown = await res.json();
    if (Array.isArray(data)) {
      return data as RawThreadRow[];
    }
  }

  // Fallback for servers that do not support select/extract projection (e.g. HTTP 422).
  const fallback = await client.threads.search({
    limit: pageSize,
    offset: pageIndex * pageSize,
    sortBy: "updated_at" as const,
    sortOrder: "desc" as const,
    status,
    ...(metadata ? { metadata } : {}),
  });
  return fallback as unknown as RawThreadRow[];
};

export function useThreads(props: {
  status?: Thread["status"];
  limit?: number;
}) {
  const client = useClient();
  const pageSize = props.limit || DEFAULT_PAGE_SIZE;

  return useSWRInfinite(
    (pageIndex: number, previousPageData: ThreadItem[] | null) => {
      const config = getConfig();
      const apiKey =
        config?.langsmithApiKey ||
        process.env.NEXT_PUBLIC_LANGSMITH_API_KEY ||
        "";

      if (!config) {
        return null;
      }

      if (previousPageData && previousPageData.length === 0) {
        return null;
      }

      return {
        kind: "threads" as const,
        pageIndex,
        pageSize,
        deploymentUrl: config.deploymentUrl,
        assistantId: config.assistantId,
        apiKey,
        status: props?.status,
      };
    },
    async ({
      deploymentUrl,
      apiKey,
      assistantId,
      status,
      pageIndex,
      pageSize,
    }: {
      kind: "threads";
      pageIndex: number;
      pageSize: number;
      deploymentUrl: string;
      assistantId: string;
      apiKey: string;
      status?: Thread["status"];
    }) => {
      const threads = await fetchProjectedThreads({
        client,
        deploymentUrl,
        apiKey,
        assistantId,
        status,
        pageIndex,
        pageSize,
      });

      return threads.map((thread): ThreadItem => {
        const { title, description } = extractThreadTitleAndDescription(thread);
        return {
          id: thread.thread_id,
          workspaceId:
            isRecord(thread.metadata) &&
            typeof thread.metadata.workspace_id === "string"
              ? thread.metadata.workspace_id
              : undefined,
          updatedAt: new Date(thread.updated_at),
          status: thread.status,
          title,
          description,
          assistantId,
        };
      });
    },
    {
      revalidateFirstPage: true,
      revalidateOnFocus: true,
    }
  );
}
