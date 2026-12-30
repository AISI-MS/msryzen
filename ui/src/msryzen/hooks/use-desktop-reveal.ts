"use client";

import { useCallback, useEffect, useState } from "react";
import { toast } from "sonner";
import { useWorkspaces } from "@/msryzen/hooks/use-workspaces";
import { useLocale } from "@/msryzen/i18n";
import {
  getDesktopBridge,
  joinHostPath,
  type MsryzenDesktopBridge,
} from "@/msryzen/lib/desktop-bridge";

export function useDesktopReveal(
  deploymentUrl: string,
  workspaceId: string | null
) {
  const { t } = useLocale();
  const { workspaces } = useWorkspaces(deploymentUrl);
  const [bridge, setBridge] = useState<MsryzenDesktopBridge | null>(null);

  useEffect(() => {
    setBridge(getDesktopBridge());
  }, []);

  const workspacePath =
    workspaces?.find((ws) => ws.id === workspaceId)?.path ?? null;
  const canReveal = Boolean(bridge?.isDesktop && workspacePath);

  const revealPath = useCallback(
    (relPath?: string | null) => {
      if (!bridge || !workspacePath) return;
      const target = joinHostPath(workspacePath, relPath);
      void bridge.showInFolder(target).catch((err: unknown) => {
        const msg = err instanceof Error ? err.message : String(err);
        toast.error(t("files.revealFailed", { error: msg }));
      });
    },
    [bridge, workspacePath, t]
  );

  return { canReveal, revealPath };
}
