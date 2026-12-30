"use client";

import { createContext, useContext, useMemo, ReactNode } from "react";
import { Client } from "@langchain/langgraph-sdk";

interface ClientContextValue {
  client: Client;
}

const ClientContext = createContext<ClientContextValue | null>(null);

interface ClientProviderProps {
  children: ReactNode;
  deploymentUrl: string;
  apiKey: string;
}

const NULL_BODY_STATUSES = new Set([204, 205, 304]);

const createAbortError = (): DOMException =>
  new DOMException("AbortError", "AbortError");

const isAbortError = (err: unknown): boolean =>
  err instanceof Error && err.name === "AbortError";

// Chrome often rejects aborted ReadableStream reads with TypeError: network error
// instead of AbortError, which makes StreamManager surface false stream errors on switch.
const wrapAbortNormalizedBody = (
  body: ReadableStream<Uint8Array>,
  signal: AbortSignal
): ReadableStream<Uint8Array> => {
  const reader = body.getReader();
  return new ReadableStream<Uint8Array>({
    async pull(controller) {
      try {
        const { done, value } = await reader.read();
        if (done) {
          controller.close();
          return;
        }
        controller.enqueue(value);
      } catch (err) {
        if (signal.aborted && !isAbortError(err)) {
          controller.error(createAbortError());
          return;
        }
        controller.error(err);
      }
    },
    async cancel(reason) {
      try {
        await reader.cancel(reason);
      } catch {
        // Ignore cancellation errors from an already-aborted underlying stream.
      }
    },
  });
};

const createAbortNormalizedFetch = (): typeof fetch => {
  return async (
    input: RequestInfo | URL,
    init?: RequestInit
  ): Promise<Response> => {
    const signal =
      init?.signal ?? (input instanceof Request ? input.signal : undefined);
    try {
      const response = await globalThis.fetch(input, init);
      if (
        !response.body ||
        !signal ||
        NULL_BODY_STATUSES.has(response.status)
      ) {
        return response;
      }
      return new Response(wrapAbortNormalizedBody(response.body, signal), {
        status: response.status,
        statusText: response.statusText,
        headers: response.headers,
      });
    } catch (err) {
      if (signal?.aborted && !isAbortError(err)) {
        throw createAbortError();
      }
      throw err;
    }
  };
};

export function ClientProvider({
  children,
  deploymentUrl,
  apiKey,
}: ClientProviderProps) {
  const client = useMemo(() => {
    return new Client({
      apiUrl: deploymentUrl,
      callerOptions: {
        fetch: createAbortNormalizedFetch(),
      },
      defaultHeaders: {
        "Content-Type": "application/json",
        "X-Api-Key": apiKey,
      },
    });
  }, [deploymentUrl, apiKey]);

  const value = useMemo(() => ({ client }), [client]);

  return (
    <ClientContext.Provider value={value}>{children}</ClientContext.Provider>
  );
}

export function useClient(): Client {
  const context = useContext(ClientContext);

  if (!context) {
    throw new Error("useClient must be used within a ClientProvider");
  }
  return context.client;
}
