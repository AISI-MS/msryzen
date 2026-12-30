"use client";

import { useEffect, useState } from "react";
import { fetchFilePreview } from "@/msryzen/api/client";
import { type MessageKey, useLocale } from "@/msryzen/i18n";
import {
  useWorkbenchMessages,
  type WorkbenchTranslator,
} from "@/msryzen/i18n/workbench-messages";
import type { FilePreviewResponse } from "@/msryzen/types";

const formatPreviewError = (
  err: unknown,
  t: (key: MessageKey, params?: Record<string, string | number>) => string,
  tw: WorkbenchTranslator
): string => {
  const errorCode =
    err && typeof err === "object" && "errorCode" in err
      ? (err as { errorCode?: unknown }).errorCode
      : undefined;
  if (errorCode === "FILE_NOT_FOUND") {
    return tw("preview.error.notFound");
  }
  if (errorCode === "PATH_OUTSIDE_WORKSPACE") {
    return tw("preview.error.outsideWorkspace");
  }
  const msg = err instanceof Error ? err.message : String(err);
  return t("preview.failed", { error: msg });
};

export const useFilePreviewFetch = (params: {
  isActive: boolean;
  filePath: string | null;
  deploymentUrl: string;
  workspaceId: string | null;
  needsTextFetch: boolean;
}) => {
  const { isActive, filePath, deploymentUrl, workspaceId, needsTextFetch } =
    params;
  const { t } = useLocale();
  const { tw } = useWorkbenchMessages();
  const [loading, setLoading] = useState(false);
  const [errorMessage, setErrorMessage] = useState<string | null>(null);
  const [preview, setPreview] = useState<FilePreviewResponse | null>(null);

  useEffect(() => {
    const canFetch = Boolean(
      isActive && filePath && deploymentUrl && workspaceId && needsTextFetch
    );
    if (!canFetch || !filePath || !workspaceId) {
      if (!filePath || !workspaceId || !needsTextFetch) {
        setPreview(null);
        setErrorMessage(null);
        setLoading(false);
      }
      return;
    }
    let active = true;
    setLoading(true);
    setErrorMessage(null);
    void fetchFilePreview(deploymentUrl, workspaceId, filePath)
      .then((res) => {
        if (active) setPreview(res);
      })
      .catch((err: unknown) => {
        if (!active) return;
        setErrorMessage(formatPreviewError(err, t, tw));
      })
      .finally(() => {
        if (active) setLoading(false);
      });
    return () => {
      active = false;
    };
  }, [isActive, filePath, deploymentUrl, workspaceId, needsTextFetch, t, tw]);

  return { loading, errorMessage, preview };
};
