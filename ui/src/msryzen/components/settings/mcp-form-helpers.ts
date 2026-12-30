import type { ExtensionsTranslator } from "@/msryzen/i18n/extensions-messages";
import {
  buildSecretPatch,
  isValidHttpUrl,
  MCP_DEFAULT_TIMEOUT_S,
  parseMcpTimeout,
  parseStdioArgsLines,
  type SecretRowDraft,
  validateMcpServerName,
} from "@/msryzen/lib/mcp-json-import";
import type {
  McpServerUpsertPayload,
  McpServerView,
  McpTransportKind,
} from "@/msryzen/types";

export type McpFormDraft = {
  name: string;
  transport: McpTransportKind;
  timeoutText: string;
  enabled: boolean;
  url: string;
  headerRows: SecretRowDraft[];
  command: string;
  argsText: string;
  envRows: SecretRowDraft[];
};

let rowSeq = 0;

export const createEmptySecretRow = (): SecretRowDraft => {
  rowSeq += 1;
  return { id: `kv-${rowSeq}`, key: "", value: "", isSaved: false };
};

export const createSavedSecretRows = (
  keys: readonly string[]
): SecretRowDraft[] =>
  keys.map((key) => {
    rowSeq += 1;
    return { id: `kv-saved-${rowSeq}`, key, value: "", isSaved: true };
  });

export const createInitialMcpDraft = (
  server: McpServerView | null
): McpFormDraft => {
  if (!server) {
    return {
      name: "",
      transport: "http",
      timeoutText: String(MCP_DEFAULT_TIMEOUT_S),
      enabled: true,
      url: "",
      headerRows: [],
      command: "",
      argsText: "",
      envRows: [],
    };
  }
  return {
    name: server.name,
    transport: server.transport,
    timeoutText: String(server.timeout_s),
    enabled: server.enabled,
    url: server.url ?? "",
    headerRows: createSavedSecretRows(server.header_keys),
    command: server.command ?? "",
    argsText: server.args.join("\n"),
    envRows: createSavedSecretRows(server.env_keys),
  };
};

const buildHttpFormPayload = (
  draft: McpFormDraft,
  editingServer: McpServerView | null,
  timeoutS: number,
  te: ExtensionsTranslator
):
  | { ok: true; payload: McpServerUpsertPayload }
  | { ok: false; error: string } => {
  const url = draft.url.trim();
  if (!isValidHttpUrl(url)) {
    return { ok: false, error: te("form.err.invalidUrl") };
  }
  const headers = buildSecretPatch(
    draft.headerRows,
    editingServer?.header_keys ?? []
  );
  const payload: McpServerUpsertPayload = {
    transport: "http",
    url,
    enabled: draft.enabled,
    timeout_s: timeoutS,
  };
  if (!editingServer) payload.clear_headers = true;
  if (headers) payload.headers = headers;
  return { ok: true, payload };
};

const buildStdioFormPayload = (
  draft: McpFormDraft,
  editingServer: McpServerView | null,
  timeoutS: number,
  te: ExtensionsTranslator
):
  | { ok: true; payload: McpServerUpsertPayload }
  | { ok: false; error: string } => {
  const command = draft.command.trim();
  if (!command) {
    return { ok: false, error: te("form.err.missingCommand") };
  }
  const env = buildSecretPatch(draft.envRows, editingServer?.env_keys ?? []);
  const payload: McpServerUpsertPayload = {
    transport: "stdio",
    command,
    args: parseStdioArgsLines(draft.argsText),
    enabled: draft.enabled,
    timeout_s: timeoutS,
  };
  if (!editingServer) payload.clear_env = true;
  if (env) payload.env = env;
  return { ok: true, payload };
};

export const buildMcpFormPayload = (
  draft: McpFormDraft,
  editingServer: McpServerView | null,
  existingNames: ReadonlySet<string>,
  te: ExtensionsTranslator
):
  | { ok: true; name: string; payload: McpServerUpsertPayload }
  | { ok: false; error: string } => {
  const name = draft.name.trim();
  if (!validateMcpServerName(name)) {
    return { ok: false, error: te("form.err.invalidName") };
  }
  if (!editingServer && existingNames.has(name)) {
    return { ok: false, error: te("form.err.duplicateName", { name }) };
  }
  const timeoutS = parseMcpTimeout(draft.timeoutText);
  if (timeoutS === null) {
    return { ok: false, error: te("form.err.invalidTimeout") };
  }

  const built =
    draft.transport === "http"
      ? buildHttpFormPayload(draft, editingServer, timeoutS, te)
      : buildStdioFormPayload(draft, editingServer, timeoutS, te);
  if (!built.ok) return built;
  return { ok: true, name, payload: built.payload };
};
