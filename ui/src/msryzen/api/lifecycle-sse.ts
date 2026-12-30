"use client";

export type LifecycleSseEvent = {
  event: string;
  data: string;
  id?: string;
};

export type LifecycleStreamOptions = {
  deploymentUrl: string;
  threadId: string;
  apiKey?: string;
  signal: AbortSignal;
  onEvent: (frame: LifecycleSseEvent) => void;
  onOpen?: () => void;
};

type FrameDraft = {
  event: string;
  dataLines: string[];
  id?: string;
};

const BACKOFF_MS = [1000, 2000, 5000] as const;

const buildStreamUrl = (deploymentUrl: string, threadId: string): string => {
  const base = deploymentUrl.replace(/\/+$/, "");
  return `${base}/threads/${encodeURIComponent(threadId)}/stream?stream_mode=lifecycle`;
};

const buildHeaders = (apiKey?: string): Record<string, string> => {
  const headers: Record<string, string> = { Accept: "text/event-stream" };
  if (apiKey) headers["X-Api-Key"] = apiKey;
  return headers;
};

const sleepAbortable = (ms: number, signal: AbortSignal): Promise<void> =>
  new Promise((resolve) => {
    if (signal.aborted) {
      resolve();
      return;
    }
    const onAbort = () => {
      window.clearTimeout(timer);
      resolve();
    };
    const timer = window.setTimeout(() => {
      signal.removeEventListener("abort", onAbort);
      resolve();
    }, ms);
    signal.addEventListener("abort", onAbort, { once: true });
  });

const createDraft = (): FrameDraft => ({ event: "message", dataLines: [] });

const applySseLine = (line: string, draft: FrameDraft): void => {
  if (line.startsWith(":")) return;
  const colonIndex = line.indexOf(":");
  const field = colonIndex === -1 ? line : line.slice(0, colonIndex);
  const rawValue = colonIndex === -1 ? "" : line.slice(colonIndex + 1);
  const value = rawValue.startsWith(" ") ? rawValue.slice(1) : rawValue;

  if (field === "event") {
    draft.event = value || "message";
  } else if (field === "data") {
    draft.dataLines.push(value);
  } else if (field === "id") {
    draft.id = value;
  }
};

const flushDraft = (
  draft: FrameDraft,
  onEvent: (frame: LifecycleSseEvent) => void
): void => {
  if (draft.dataLines.length === 0) {
    draft.event = "message";
    draft.id = undefined;
    return;
  }
  const frame: LifecycleSseEvent = {
    event: draft.event,
    data: draft.dataLines.join("\n"),
    ...(draft.id !== undefined ? { id: draft.id } : {}),
  };
  draft.event = "message";
  draft.dataLines = [];
  draft.id = undefined;
  onEvent(frame);
};

const processChunkLines = (
  lines: string[],
  draft: FrameDraft,
  onEvent: (frame: LifecycleSseEvent) => void
): void => {
  for (const rawLine of lines) {
    const line = rawLine.endsWith("\r") ? rawLine.slice(0, -1) : rawLine;
    if (line === "") {
      flushDraft(draft, onEvent);
    } else {
      applySseLine(line, draft);
    }
  }
};

const consumeSseStream = async (
  body: ReadableStream<Uint8Array>,
  signal: AbortSignal,
  onEvent: (frame: LifecycleSseEvent) => void
): Promise<boolean> => {
  const reader = body.getReader();
  const decoder = new TextDecoder();
  const draft = createDraft();
  let buffer = "";
  let sawBytes = false;

  // Cancel the reader directly on abort so browsers close the socket promptly.
  const onAbort = () => {
    void reader.cancel().catch(() => undefined);
  };
  signal.addEventListener("abort", onAbort, { once: true });

  try {
    while (!signal.aborted) {
      const { done, value } = await reader.read();
      if (done) break;
      if (!value || value.byteLength === 0) continue;
      sawBytes = true;
      buffer += decoder.decode(value, { stream: true });
      const parts = buffer.split("\n");
      buffer = parts.pop() ?? "";
      processChunkLines(parts, draft, onEvent);
    }
    return sawBytes;
  } finally {
    signal.removeEventListener("abort", onAbort);
    void reader.cancel().catch(() => undefined);
    reader.releaseLock();
  }
};

type SingleAttemptResult = {
  stop: boolean;
  sawBytes: boolean;
};

const runLifecycleAttempt = async (
  url: string,
  headers: Record<string, string>,
  options: LifecycleStreamOptions
): Promise<SingleAttemptResult> => {
  const { signal, onEvent, onOpen } = options;
  try {
    const res = await fetch(url, {
      method: "GET",
      headers,
      signal,
      cache: "no-store",
    });
    if (res.status >= 400 && res.status < 500) {
      void res.body?.cancel().catch(() => undefined);
      return { stop: true, sawBytes: false };
    }
    if (!res.ok || !res.body) {
      void res.body?.cancel().catch(() => undefined);
      return { stop: false, sawBytes: false };
    }
    onOpen?.();
    const sawBytes = await consumeSseStream(res.body, signal, (frame) => {
      if (!signal.aborted) onEvent(frame);
    });
    return { stop: false, sawBytes };
  } catch {
    return { stop: signal.aborted, sawBytes: false };
  }
};

// Subscribes to thread lifecycle SSE with abortable fetch and bounded backoff.
// Stops immediately on HTTP 4xx so auth/not-found errors never spin in a loop.
export const subscribeThreadLifecycle = async (
  options: LifecycleStreamOptions
): Promise<void> => {
  const url = buildStreamUrl(options.deploymentUrl, options.threadId);
  const headers = buildHeaders(options.apiKey);
  let attempt = 0;

  while (!options.signal.aborted) {
    const result = await runLifecycleAttempt(url, headers, options);
    if (result.stop || options.signal.aborted) return;
    const delayIndex = result.sawBytes
      ? 0
      : Math.min(attempt, BACKOFF_MS.length - 1);
    attempt = result.sawBytes ? 0 : attempt + 1;
    await sleepAbortable(BACKOFF_MS[delayIndex], options.signal);
  }
};
