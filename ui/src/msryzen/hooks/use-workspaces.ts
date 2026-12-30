"use client";

import { useEffect, useState } from "react";
import useSWR from "swr";
import { useQueryState } from "nuqs";
import { toast } from "sonner";
import { CONFIG_UPDATED_EVENT, getConfig } from "@/lib/config";
import {
  createWorkspace,
  deleteWorkspace,
  fetchWorkspaces,
  normalizeBaseUrl,
} from "@/msryzen/api/client";

// Registered projects plus the actions on them; shared by the sidebar and the composer's project picker.
export function useWorkspaces(deploymentUrlOverride?: string) {
  const [configUrl, setConfigUrl] = useState<string>(
    () => getConfig()?.deploymentUrl ?? ""
  );

  useEffect(() => {
    const syncConfig = () => {
      setConfigUrl(getConfig()?.deploymentUrl ?? "");
    };
    syncConfig();
    window.addEventListener(CONFIG_UPDATED_EVENT, syncConfig);
    window.addEventListener("storage", syncConfig);
    return () => {
      window.removeEventListener(CONFIG_UPDATED_EVENT, syncConfig);
      window.removeEventListener("storage", syncConfig);
    };
  }, []);

  const deploymentUrl = normalizeBaseUrl(deploymentUrlOverride ?? configUrl);
  const swr = useSWR(
    deploymentUrl ? ["workspaces", deploymentUrl] : null,
    ([, url]) => fetchWorkspaces(url)
  );
  const [workspaceId, setWorkspaceId] = useQueryState("workspace");
  const [, setThreadId] = useQueryState("threadId");

  const startNewThread = (id: string | null) => {
    if (id) setWorkspaceId(id);
    setThreadId(null);
  };

  // Registering an already registered folder simply opens that project.
  const addProject = async (path: string) => {
    if (!deploymentUrl) return;
    const result = await createWorkspace(deploymentUrl, path);
    if (!result.ok) {
      toast.error(result.message ?? `HTTP ${result.status}`);
      return;
    }
    await swr.mutate();
    startNewThread(result.id ?? null);
  };

  const removeProject = async (id: string) => {
    if (!deploymentUrl) return;
    const result = await deleteWorkspace(deploymentUrl, id);
    if (!result.ok) {
      toast.error(result.message ?? `HTTP ${result.status}`);
      return;
    }
    if (workspaceId === id) setWorkspaceId(null);
    await swr.mutate();
  };

  return {
    deploymentUrl,
    workspaces: swr.data,
    error: swr.error,
    workspaceId,
    setWorkspaceId,
    startNewThread,
    addProject,
    removeProject,
  };
}
