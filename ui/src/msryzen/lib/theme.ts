"use client";

import { useCallback, useEffect, useState } from "react";
import {
  DARK_MEDIA_QUERY,
  DEFAULT_THEME_MODE,
  MSRYZEN_THEME_CHANGED_EVENT,
  MSRYZEN_THEME_STORAGE_KEY,
  THEME_BOOT_SCRIPT,
  type ResolvedTheme,
  type ThemeMode,
} from "./theme-constants";

export {
  DEFAULT_THEME_MODE,
  MSRYZEN_THEME_CHANGED_EVENT,
  MSRYZEN_THEME_STORAGE_KEY,
  THEME_BOOT_SCRIPT,
  type ResolvedTheme,
  type ThemeMode,
};

const isThemeMode = (value: unknown): value is ThemeMode =>
  value === "system" || value === "light" || value === "dark";

const getSystemPrefersDark = (): boolean =>
  typeof window !== "undefined" &&
  typeof window.matchMedia === "function" &&
  window.matchMedia(DARK_MEDIA_QUERY).matches;

export const getStoredThemeMode = (): ThemeMode => {
  if (typeof window === "undefined") return DEFAULT_THEME_MODE;
  try {
    const raw = window.localStorage.getItem(MSRYZEN_THEME_STORAGE_KEY);
    return isThemeMode(raw) ? raw : DEFAULT_THEME_MODE;
  } catch {
    // Private browsing or disabled storage falls back to system preference.
    return DEFAULT_THEME_MODE;
  }
};

export const resolveTheme = (
  mode: ThemeMode,
  systemDark?: boolean
): ResolvedTheme => {
  if (mode === "light" || mode === "dark") {
    return mode;
  }
  const prefersDark =
    systemDark === undefined ? getSystemPrefersDark() : systemDark;
  return prefersDark ? "dark" : "light";
};

export const applyTheme = (mode: ThemeMode): ResolvedTheme => {
  const resolved = resolveTheme(mode);
  if (typeof document !== "undefined") {
    const root = document.documentElement;
    root.dataset.theme = resolved;
    root.classList.toggle("dark", resolved === "dark");
    root.style.colorScheme = resolved;
  }
  return resolved;
};

export const setThemeMode = (mode: ThemeMode): ResolvedTheme => {
  if (typeof window !== "undefined") {
    try {
      window.localStorage.setItem(MSRYZEN_THEME_STORAGE_KEY, mode);
    } catch {
      // Still apply the active theme for this session if storage is blocked.
    }
  }
  const resolved = applyTheme(mode);
  if (typeof window !== "undefined") {
    window.dispatchEvent(new Event(MSRYZEN_THEME_CHANGED_EVENT));
  }
  return resolved;
};

export type UseThemeResult = {
  mode: ThemeMode;
  resolvedTheme: ResolvedTheme;
  setThemeMode: (next: ThemeMode) => void;
};

// Defaults to deterministic values on first render so SSR and hydration match.
export function useTheme(): UseThemeResult {
  const [mode, setModeState] = useState<ThemeMode>(DEFAULT_THEME_MODE);
  const [resolvedTheme, setResolvedTheme] = useState<ResolvedTheme>("light");

  useEffect(() => {
    const sync = () => {
      const stored = getStoredThemeMode();
      setModeState(stored);
      setResolvedTheme(applyTheme(stored));
    };

    const handleStorage = (event: StorageEvent) => {
      if (event.key === null || event.key === MSRYZEN_THEME_STORAGE_KEY) {
        sync();
      }
    };

    sync();

    window.addEventListener(MSRYZEN_THEME_CHANGED_EVENT, sync);
    window.addEventListener("storage", handleStorage);

    const mediaQuery =
      typeof window.matchMedia === "function"
        ? window.matchMedia(DARK_MEDIA_QUERY)
        : null;
    mediaQuery?.addEventListener("change", sync);

    return () => {
      window.removeEventListener(MSRYZEN_THEME_CHANGED_EVENT, sync);
      window.removeEventListener("storage", handleStorage);
      mediaQuery?.removeEventListener("change", sync);
    };
  }, []);

  const updateThemeMode = useCallback((next: ThemeMode) => {
    setModeState(next);
    setResolvedTheme(setThemeMode(next));
  }, []);

  return { mode, resolvedTheme, setThemeMode: updateThemeMode };
}
