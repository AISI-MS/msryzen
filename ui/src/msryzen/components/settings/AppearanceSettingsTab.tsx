"use client";

import React from "react";
import { Check, Languages } from "lucide-react";
import { cn } from "@/lib/utils";
import type { Locale } from "@/msryzen/i18n";
import {
  type SettingsMessageKey,
  useSettingsMessages,
} from "@/msryzen/i18n/settings-messages";
import { type ThemeMode, useTheme } from "@/msryzen/lib/theme";
import {
  SettingsGroup,
  SettingsPageFrame,
  SettingsRow,
} from "./SettingsPrimitives";

type ThemePreviewProps = {
  palette: "light" | "dark";
};

// Fixed monochrome palette tokens so each card previews its target theme regardless of active mode.
function ThemePreview(props: ThemePreviewProps) {
  const { palette } = props;
  const colors =
    palette === "dark"
      ? {
          bg: "#212121",
          sidebar: "#171717",
          border: "#363636",
          bubble: "#2f2f2f",
          line: "#474747",
          accent: "#ececec",
        }
      : {
          bg: "#ffffff",
          sidebar: "#f9f9f9",
          border: "#e5e5e5",
          bubble: "#f4f4f4",
          line: "#d4d4d4",
          accent: "#0d0d0d",
        };

  return (
    <span
      aria-hidden
      className="flex h-16 w-full overflow-hidden rounded-md border"
      style={{ background: colors.bg, borderColor: colors.border }}
    >
      <span
        className="flex w-[28%] flex-col gap-1 border-r p-1.5"
        style={{ background: colors.sidebar, borderColor: colors.border }}
      >
        <span
          className="h-1.5 w-3/4 rounded-full"
          style={{ background: colors.accent }}
        />
        <span
          className="mt-1 h-1 w-full rounded-full"
          style={{ background: colors.line }}
        />
        <span
          className="h-1 w-4/5 rounded-full"
          style={{ background: colors.line }}
        />
      </span>
      <span className="flex flex-1 flex-col justify-center gap-1.5 px-2.5 py-2">
        <span
          className="ml-auto h-2.5 w-1/2 rounded-full"
          style={{ background: colors.bubble }}
        />
        <span
          className="h-1.5 w-4/5 rounded-full"
          style={{ background: colors.line }}
        />
        <span
          className="h-1.5 w-3/5 rounded-full"
          style={{ background: colors.line }}
        />
        <span
          className="mt-0.5 h-2 w-1/3 rounded-full"
          style={{ background: colors.accent }}
        />
      </span>
    </span>
  );
}

const THEME_OPTIONS: ReadonlyArray<{
  id: ThemeMode;
  labelKey: SettingsMessageKey;
}> = [
  { id: "system", labelKey: "appearance.theme.system" },
  { id: "light", labelKey: "appearance.theme.light" },
  { id: "dark", labelKey: "appearance.theme.dark" },
];

const LANGUAGE_OPTIONS: ReadonlyArray<{
  id: Locale;
  labelKey: SettingsMessageKey;
}> = [
  { id: "zh", labelKey: "appearance.language.zh" },
  { id: "en", labelKey: "appearance.language.en" },
];

export function AppearanceSettingsTab() {
  const { locale, setLocale, ts } = useSettingsMessages();
  const { mode, setThemeMode } = useTheme();

  return (
    <SettingsPageFrame title={ts("appearance.title")}>
      <div className="flex flex-col gap-6">
        <SettingsGroup
          title={ts("appearance.themeGroup")}
          hint={ts("appearance.themeHint")}
        >
          <div className="p-4">
            <div
              role="radiogroup"
              aria-label={ts("appearance.themeAria")}
              className="grid max-w-lg grid-cols-3 gap-3"
            >
              {THEME_OPTIONS.map((option) => {
                const active = mode === option.id;
                return (
                  <button
                    key={option.id}
                    type="button"
                    role="radio"
                    aria-checked={active}
                    data-testid={`theme-${option.id}`}
                    onClick={() => setThemeMode(option.id)}
                    className={cn(
                      "flex flex-col items-stretch gap-2 rounded-lg border p-2 text-[13px] text-foreground transition-colors outline-none hover:bg-hover focus-visible:ring-2 focus-visible:ring-ring",
                      active
                        ? "border-foreground bg-selected/40 font-medium ring-1 ring-foreground"
                        : "border-line bg-card"
                    )}
                  >
                    {option.id === "system" ? (
                      <span
                        aria-hidden
                        className="relative block h-16 w-full"
                      >
                        <span className="absolute inset-0">
                          <ThemePreview palette="light" />
                        </span>
                        <span
                          className="absolute inset-0"
                          style={{ clipPath: "inset(0 0 0 50%)" }}
                        >
                          <ThemePreview palette="dark" />
                        </span>
                      </span>
                    ) : (
                      <ThemePreview palette={option.id} />
                    )}
                    <span className="flex items-center justify-center gap-1 text-center">
                      {active && <Check className="h-3.5 w-3.5" aria-hidden />}
                      <span>{ts(option.labelKey)}</span>
                    </span>
                  </button>
                );
              })}
            </div>
          </div>
        </SettingsGroup>

        <SettingsGroup title={ts("appearance.languageGroup")}>
          <SettingsRow
            title={ts("appearance.languageTitle")}
            hint={ts("appearance.languageHint")}
          >
            <div
              role="radiogroup"
              aria-label={ts("appearance.languageAria")}
              className="inline-flex rounded-lg border border-line bg-surface-2 p-0.5"
            >
              {LANGUAGE_OPTIONS.map((option) => {
                const active = locale === option.id;
                return (
                  <button
                    key={option.id}
                    type="button"
                    role="radio"
                    aria-checked={active}
                    data-testid={`locale-${option.id}`}
                    onClick={() => setLocale(option.id)}
                    className={cn(
                      "inline-flex items-center gap-1.5 rounded-md px-3 py-1.5 text-[13px] transition-colors outline-none focus-visible:ring-2 focus-visible:ring-ring",
                      active
                        ? "bg-card font-medium text-foreground ring-1 ring-line"
                        : "text-fg-muted hover:text-foreground"
                    )}
                  >
                    <Languages className="h-3.5 w-3.5" aria-hidden />
                    <span>{ts(option.labelKey)}</span>
                  </button>
                );
              })}
            </div>
          </SettingsRow>
        </SettingsGroup>
      </div>
    </SettingsPageFrame>
  );
}
