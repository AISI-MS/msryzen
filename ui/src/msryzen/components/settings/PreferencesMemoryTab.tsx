"use client";

import React, { useCallback, useEffect, useMemo, useState } from "react";
import { Loader2 } from "lucide-react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import {
  fetchPreferencesMemory,
  savePreferencesMemory,
} from "@/msryzen/api/memory-client";
import { useSettingsMessages } from "@/msryzen/i18n/settings-messages";

type PreferencesMemoryTabProps = {
  deploymentUrl: string;
};

const utf8ByteLength = (text: string): number =>
  new TextEncoder().encode(text).length;

export function PreferencesMemoryTab(props: PreferencesMemoryTabProps) {
  const { deploymentUrl } = props;
  const { ts } = useSettingsMessages();
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [savedContent, setSavedContent] = useState("");
  const [draft, setDraft] = useState("");
  const [maxBytes, setMaxBytes] = useState(8192);
  const [errorMessage, setErrorMessage] = useState<string | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    setErrorMessage(null);
    try {
      const payload = await fetchPreferencesMemory(deploymentUrl);
      setSavedContent(payload.content);
      setDraft(payload.content);
      setMaxBytes(payload.max_bytes);
    } catch (err) {
      const message = err instanceof Error ? err.message : String(err);
      setErrorMessage(ts("preferences.loadFailed", { error: message }));
    } finally {
      setLoading(false);
    }
  }, [deploymentUrl, ts]);

  useEffect(() => {
    void load();
  }, [load]);

  const usedBytes = useMemo(() => utf8ByteLength(draft), [draft]);
  const isOverLimit = usedBytes > maxBytes;
  const isDirty = draft !== savedContent;

  const handleSave = async (nextContent: string, isClear: boolean) => {
    setSaving(true);
    setErrorMessage(null);
    try {
      const updated = await savePreferencesMemory(deploymentUrl, nextContent);
      setSavedContent(updated.content);
      setDraft(updated.content);
      toast.success(
        isClear ? ts("preferences.cleared") : ts("preferences.saved")
      );
    } catch (err) {
      const message = err instanceof Error ? err.message : String(err);
      const formatted = ts("preferences.saveFailed", { error: message });
      setErrorMessage(formatted);
      toast.error(formatted);
    } finally {
      setSaving(false);
    }
  };

  if (loading) {
    return (
      <div className="flex flex-1 items-center justify-center gap-2 py-16 text-sm text-fg-muted">
        <Loader2 className="h-4 w-4 animate-spin" aria-hidden />
        <span>{ts("shell.loading")}</span>
      </div>
    );
  }

  return (
    <div
      data-testid="settings-preferences-tab"
      className="flex flex-1 flex-col gap-4"
    >
      <div>
        <h3 className="text-base font-semibold text-foreground">
          {ts("preferences.title")}
        </h3>
        <p className="mt-1 text-xs leading-relaxed text-fg-muted">
          {ts("preferences.subtitle")}
        </p>
      </div>

      {errorMessage && (
        <div
          role="alert"
          className="rounded-lg border border-destructive/30 bg-destructive/5 px-3 py-2 text-xs text-danger"
        >
          {errorMessage}
        </div>
      )}

      <div className="flex flex-col gap-2">
        <textarea
          data-testid="preferences-memory-textarea"
          value={draft}
          onChange={(e) => setDraft(e.target.value)}
          placeholder={ts("preferences.placeholder")}
          rows={12}
          className="w-full resize-y rounded-xl border border-line bg-card p-3 font-mono text-xs leading-relaxed text-foreground placeholder:text-fg-subtle focus-visible:border-line-strong focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
        />
        <div className="flex items-center justify-between gap-2 text-[11px]">
          <span
            className={
              isOverLimit
                ? "font-medium text-danger"
                : "font-mono tabular-nums text-fg-subtle"
            }
          >
            {isOverLimit
              ? ts("preferences.tooLarge", { max: maxBytes })
              : ts("preferences.bytes", { used: usedBytes, max: maxBytes })}
          </span>
          <span className="font-mono text-fg-subtle">/memories/AGENTS.md</span>
        </div>
      </div>

      <div className="flex items-center justify-end gap-2">
        <Button
          type="button"
          variant="outline"
          size="sm"
          disabled={saving || (draft.length === 0 && savedContent.length === 0)}
          onClick={() => void handleSave("", true)}
        >
          {ts("preferences.clear")}
        </Button>
        <Button
          type="button"
          size="sm"
          data-testid="preferences-memory-save"
          disabled={saving || isOverLimit || !isDirty}
          onClick={() => void handleSave(draft, false)}
        >
          {saving ? ts("preferences.saving") : ts("preferences.save")}
        </Button>
      </div>
    </div>
  );
}
