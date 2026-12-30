"use client";

import { useCallback, useEffect, useState } from "react";
import { EN_MESSAGES } from "./en";
import { type MessageKey, ZH_MESSAGES } from "./zh";

export type Locale = "zh" | "en";
export type { MessageKey };

export const DEFAULT_LOCALE: Locale = "zh";

const LOCALE_STORAGE_KEY = "msryzen:locale";
const LOCALE_UPDATED_EVENT = "msryzen:locale-updated";

const DICTIONARIES: Record<Locale, Record<MessageKey, string>> = {
  zh: ZH_MESSAGES,
  en: EN_MESSAGES,
};

const isLocale = (value: unknown): value is Locale =>
  value === "zh" || value === "en";

const syncDocumentLang = (locale: Locale): void => {
  if (typeof document !== "undefined") {
    document.documentElement.lang = locale === "zh" ? "zh-CN" : "en";
  }
};

export const readStoredLocale = (): Locale => {
  if (typeof window === "undefined") return DEFAULT_LOCALE;
  try {
    const raw = window.localStorage.getItem(LOCALE_STORAGE_KEY);
    return isLocale(raw) ? raw : DEFAULT_LOCALE;
  } catch {
    return DEFAULT_LOCALE;
  }
};

export const getStoredLocale = readStoredLocale;

export const writeStoredLocale = (locale: Locale): void => {
  syncDocumentLang(locale);
  if (typeof window === "undefined") return;
  try {
    window.localStorage.setItem(LOCALE_STORAGE_KEY, locale);
    window.dispatchEvent(new Event(LOCALE_UPDATED_EVENT));
  } catch {
    // Ignore storage quota or private-mode errors; active state still updates.
  }
};

export const setLocale = writeStoredLocale;

export const translate = (
  key: MessageKey,
  locale: Locale = DEFAULT_LOCALE,
  params?: Record<string, string | number>
): string => {
  const template = DICTIONARIES[locale][key];
  if (!params) return template;
  return template.replace(/\{(\w+)\}/g, (_, name: string) => {
    const value = params[name];
    return value === undefined ? `{${name}}` : String(value);
  });
};

export const t = (
  key: MessageKey,
  params?: Record<string, string | number>
): string => translate(key, readStoredLocale(), params);

export type Translator = (
  key: MessageKey,
  params?: Record<string, string | number>
) => string;

// Defaults to DEFAULT_LOCALE on first render so SSR and client hydration match cleanly.
export function useLocale() {
  const [locale, setLocaleState] = useState<Locale>(DEFAULT_LOCALE);

  useEffect(() => {
    const sync = () => {
      const stored = readStoredLocale();
      setLocaleState(stored);
      syncDocumentLang(stored);
    };
    sync();
    window.addEventListener(LOCALE_UPDATED_EVENT, sync);
    window.addEventListener("storage", sync);
    return () => {
      window.removeEventListener(LOCALE_UPDATED_EVENT, sync);
      window.removeEventListener("storage", sync);
    };
  }, []);

  useEffect(() => {
    syncDocumentLang(locale);
  }, [locale]);

  const updateLocale = useCallback((next: Locale) => {
    setLocaleState(next);
    writeStoredLocale(next);
  }, []);

  const translateForLocale = useCallback<Translator>(
    (key, params) => translate(key, locale, params),
    [locale]
  );

  return { locale, setLocale: updateLocale, t: translateForLocale };
}
