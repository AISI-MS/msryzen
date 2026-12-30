export type ThemeMode = "system" | "light" | "dark";
export type ResolvedTheme = "light" | "dark";

export const MSRYZEN_THEME_STORAGE_KEY = "msryzen:theme";
export const MSRYZEN_THEME_CHANGED_EVENT = "msryzen:theme-changed";
export const DEFAULT_THEME_MODE: ThemeMode = "system";

export const DARK_MEDIA_QUERY = "(prefers-color-scheme: dark)";

/**
 * Static inline script executed in <head> before first paint so dark-mode users
 * never experience an initial light-theme flash.
 */
export const THEME_BOOT_SCRIPT = `(function(){try{var s=localStorage.getItem(${JSON.stringify(
  MSRYZEN_THEME_STORAGE_KEY
)});var d=s==="dark"||(s!=="light"&&typeof window.matchMedia==="function"&&window.matchMedia(${JSON.stringify(
  DARK_MEDIA_QUERY
)}).matches);var r=d?"dark":"light";var el=document.documentElement;el.dataset.theme=r;el.classList.toggle("dark",d);el.style.colorScheme=r;}catch(_e){}})();`;
