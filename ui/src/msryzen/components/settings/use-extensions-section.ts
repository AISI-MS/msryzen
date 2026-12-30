"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { toast } from "sonner";
import {
  deleteMcpServer,
  deleteUserSkill,
  fetchExtensionSkills,
  fetchMcpServers,
  refreshExtensionSkills,
  setMcpServerEnabled,
  testMcpServer,
  upsertMcpServer,
} from "@/msryzen/api/client";
import {
  type ExtensionsTranslator,
  useExtensionsMessages,
} from "@/msryzen/i18n/extensions-messages";
import type { McpImportEntry } from "@/msryzen/lib/mcp-json-import";
import type {
  ExtensionSkillsOverview,
  ExtensionSkillView,
  McpServersOverview,
  McpServerUpsertPayload,
  McpServerView,
  McpSummary,
  McpTestResult,
} from "@/msryzen/types";

const formatError = (err: unknown): string =>
  err instanceof Error ? err.message : String(err);

const formatImportFailure = (
  info: { name: string; imported: number; skipped: number; error: string },
  te: ExtensionsTranslator
): string => {
  const { name, imported, skipped, error } = info;
  if (imported > 0 && skipped > 0) {
    return te("mcp.importPartialFailed", { name, imported, skipped, error });
  }
  if (imported > 0) {
    return te("mcp.importPartialNoSkip", { name, imported, error });
  }
  if (skipped > 0) {
    return te("mcp.importFailedWithSkipped", { name, skipped, error });
  }
  return te("mcp.importEntryFailed", { name, error });
};

const computeMcpSummary = (servers: McpServerView[]): McpSummary => {
  let connected = 0;
  let error = 0;
  let disabled = 0;
  let toolCount = 0;
  for (const srv of servers) {
    if (srv.status === "connected") {
      connected += 1;
      toolCount += srv.tools.length;
    } else if (srv.status === "error") {
      error += 1;
    } else {
      disabled += 1;
    }
  }
  return {
    total: servers.length,
    connected,
    error,
    disabled,
    tool_count: toolCount,
  };
};

const upsertInList = (
  list: McpServerView[],
  updated: McpServerView
): McpServerView[] => {
  const idx = list.findIndex((item) => item.name === updated.name);
  if (idx === -1) {
    return [...list, updated].sort((a, b) => a.name.localeCompare(b.name));
  }
  const next = [...list];
  next[idx] = updated;
  return next;
};

const importMcpEntries = async (
  deploymentUrl: string,
  entries: McpImportEntry[],
  onImported: (server: McpServerView) => void,
  te: ExtensionsTranslator
): Promise<void> => {
  let importedCount = 0;
  for (let i = 0; i < entries.length; i += 1) {
    const entry = entries[i];
    try {
      const updated = await upsertMcpServer(
        deploymentUrl,
        entry.name,
        entry.payload
      );
      onImported(updated);
      importedCount += 1;
    } catch (err) {
      const skipped = entries.length - i - 1;
      const msg = formatImportFailure(
        {
          name: entry.name,
          imported: importedCount,
          skipped,
          error: formatError(err),
        },
        te
      );
      throw new Error(msg, { cause: err });
    }
  }
};

const useMcpServersState = (
  deploymentUrl: string,
  te: ExtensionsTranslator
) => {
  const [servers, setServers] = useState<McpServerView[]>([]);
  const summary = useMemo(() => computeMcpSummary(servers), [servers]);
  const [refreshingMcp, setRefreshingMcp] = useState(false);
  const [togglingName, setTogglingName] = useState<string | null>(null);
  const [testingName, setTestingName] = useState<string | null>(null);
  const [deletingServerName, setDeletingServerName] = useState<string | null>(
    null
  );

  const applyMcpOverview = useCallback((overview: McpServersOverview) => {
    setServers(overview.servers);
  }, []);

  const applyServerUpdate = useCallback((updated: McpServerView) => {
    setServers((prev) => upsertInList(prev, updated));
  }, []);

  const handleRefreshMcp = async () => {
    if (!deploymentUrl) return;
    setRefreshingMcp(true);
    try {
      applyMcpOverview(await fetchMcpServers(deploymentUrl));
      toast.success(te("mcp.refreshed"));
    } catch (err) {
      toast.error(te("page.loadFailed", { error: formatError(err) }));
    } finally {
      setRefreshingMcp(false);
    }
  };

  const handleToggleServer = async (name: string, enabled: boolean) => {
    if (!deploymentUrl) return;
    setTogglingName(name);
    try {
      const updated = await setMcpServerEnabled(deploymentUrl, name, enabled);
      applyServerUpdate(updated);
      toast.success(te(enabled ? "mcp.toggledOn" : "mcp.toggledOff", { name }));
    } catch (err) {
      toast.error(te("mcp.toggleFailed", { error: formatError(err) }));
    } finally {
      setTogglingName(null);
    }
  };

  const handleTestSavedServer = async (name: string) => {
    if (!deploymentUrl) return;
    setTestingName(name);
    try {
      const result = await testMcpServer(deploymentUrl, name);
      if (result.ok) {
        toast.success(
          te("mcp.testOk", {
            count: result.tools.length,
            latency: result.latency_ms,
          })
        );
      } else {
        toast.error(
          te("mcp.testFailed", {
            error: result.error_message ?? "Unknown error",
          })
        );
      }
      applyMcpOverview(await fetchMcpServers(deploymentUrl));
    } catch (err) {
      toast.error(te("mcp.testFailed", { error: formatError(err) }));
    } finally {
      setTestingName(null);
    }
  };

  const handleTestDraftServer = async (
    name: string,
    payload: McpServerUpsertPayload
  ): Promise<McpTestResult> => {
    if (!deploymentUrl) {
      throw new Error(te("page.missingBackend"));
    }
    return testMcpServer(deploymentUrl, name, payload);
  };

  const handleSaveServer = async (
    name: string,
    payload: McpServerUpsertPayload
  ) => {
    if (!deploymentUrl) {
      throw new Error(te("page.missingBackend"));
    }
    const updated = await upsertMcpServer(deploymentUrl, name, payload);
    applyServerUpdate(updated);
    toast.success(te("mcp.saved", { name: updated.name }));
  };

  const handleImportServers = async (entries: McpImportEntry[]) => {
    if (!deploymentUrl) {
      throw new Error(te("page.missingBackend"));
    }
    await importMcpEntries(deploymentUrl, entries, applyServerUpdate, te);
    toast.success(te("mcp.imported", { count: entries.length }));
  };

  const handleDeleteServer = async (name: string) => {
    if (!deploymentUrl) return;
    setDeletingServerName(name);
    try {
      await deleteMcpServer(deploymentUrl, name);
      setServers((prev) => prev.filter((item) => item.name !== name));
      toast.success(te("mcp.deleted", { name }));
    } catch (err) {
      toast.error(te("mcp.deleteFailed", { error: formatError(err) }));
    } finally {
      setDeletingServerName(null);
    }
  };

  return {
    servers,
    summary,
    refreshingMcp,
    togglingName,
    testingName,
    deletingServerName,
    applyMcpOverview,
    handleRefreshMcp,
    handleToggleServer,
    handleTestSavedServer,
    handleTestDraftServer,
    handleSaveServer,
    handleImportServers,
    handleDeleteServer,
  };
};

const useExtensionSkillsState = (
  deploymentUrl: string,
  te: ExtensionsTranslator
) => {
  const [userSkillsDir, setUserSkillsDir] = useState("");
  const [skills, setSkills] = useState<ExtensionSkillView[]>([]);
  const [refreshingSkills, setRefreshingSkills] = useState(false);
  const [deletingSkillName, setDeletingSkillName] = useState<string | null>(
    null
  );

  const applySkillsOverview = useCallback(
    (overview: ExtensionSkillsOverview) => {
      setUserSkillsDir(overview.user_skills_dir);
      setSkills(overview.skills);
    },
    []
  );

  const handleRefreshSkills = async () => {
    if (!deploymentUrl) return;
    setRefreshingSkills(true);
    try {
      applySkillsOverview(await refreshExtensionSkills(deploymentUrl));
      toast.success(te("skills.refreshed"));
    } catch (err) {
      toast.error(te("skills.refreshFailed", { error: formatError(err) }));
    } finally {
      setRefreshingSkills(false);
    }
  };

  const handleDeleteSkill = async (dirName: string, displayName: string) => {
    if (!deploymentUrl) return;
    setDeletingSkillName(dirName);
    try {
      await deleteUserSkill(deploymentUrl, dirName);
      applySkillsOverview(await fetchExtensionSkills(deploymentUrl));
      toast.success(te("skills.deleted", { name: displayName }));
    } catch (err) {
      toast.error(te("skills.deleteFailed", { error: formatError(err) }));
    } finally {
      setDeletingSkillName(null);
    }
  };

  return {
    userSkillsDir,
    skills,
    refreshingSkills,
    deletingSkillName,
    applySkillsOverview,
    handleRefreshSkills,
    handleDeleteSkill,
  };
};

export const useExtensionsSection = (deploymentUrl: string) => {
  const { te } = useExtensionsMessages();
  const teRef = useRef(te);
  teRef.current = te;

  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState<string | null>(null);
  const mcpState = useMcpServersState(deploymentUrl, te);
  const skillsState = useExtensionSkillsState(deploymentUrl, te);
  const { applyMcpOverview } = mcpState;
  const { applySkillsOverview } = skillsState;

  useEffect(() => {
    if (!deploymentUrl) {
      setLoading(false);
      return;
    }
    let active = true;
    setLoading(true);
    setLoadError(null);
    void Promise.all([
      fetchMcpServers(deploymentUrl),
      fetchExtensionSkills(deploymentUrl),
    ])
      .then(([mcpOverview, skillsOverview]) => {
        if (!active) return;
        applyMcpOverview(mcpOverview);
        applySkillsOverview(skillsOverview);
      })
      .catch((err: unknown) => {
        if (active) {
          setLoadError(
            teRef.current("page.loadFailed", { error: formatError(err) })
          );
        }
      })
      .finally(() => {
        if (active) setLoading(false);
      });
    return () => {
      active = false;
    };
  }, [deploymentUrl, applyMcpOverview, applySkillsOverview]);

  return {
    loading,
    loadError,
    ...mcpState,
    ...skillsState,
  };
};
