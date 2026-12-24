"use client";

import { useSyncExternalStore } from "react";

export type Theme = "dark" | "light";
const KEY = "sentinel.theme";

/** Inline script (runs before paint) to avoid a theme flash. */
export const THEME_BOOT = `try{var t=localStorage.getItem('${KEY}');document.documentElement.dataset.theme=(t==='light'||t==='dark')?t:'dark'}catch(e){document.documentElement.dataset.theme='dark'}`;

function subscribeTheme(cb: () => void) {
  window.addEventListener("sentinel-theme", cb);
  return () => window.removeEventListener("sentinel-theme", cb);
}
function themeSnapshot(): Theme {
  return document.documentElement.dataset.theme === "light" ? "light" : "dark";
}

export function useTheme(): [Theme, (t: Theme) => void] {
  const theme = useSyncExternalStore(subscribeTheme, themeSnapshot, () => "dark" as Theme);
  const set = (t: Theme) => {
    document.documentElement.dataset.theme = t;
    try {
      localStorage.setItem(KEY, t);
    } catch {
      /* private mode */
    }
    window.dispatchEvent(new CustomEvent("sentinel-theme", { detail: t }));
  };
  return [theme, set];
}

/** Read CSS token values for canvas-based charts. */
export function tokens() {
  const cs = getComputedStyle(document.documentElement);
  const v = (n: string) => cs.getPropertyValue(n).trim();
  return {
    canvas: v("--canvas"),
    panel: v("--panel"),
    inset: v("--inset"),
    border: v("--border"),
    borderStrong: v("--border-strong"),
    text: v("--text"),
    text2: v("--text-2"),
    text3: v("--text-3"),
    accent: v("--accent"),
    accentWeak: v("--accent-weak"),
    control: v("--control"),
    observed: v("--observed"),
    warn: v("--warn"),
    warnWeak: v("--warn-weak"),
    fail: v("--fail"),
    failWeak: v("--fail-weak"),
    ok: v("--ok"),
    info: v("--info"),
  };
}
export type Tokens = ReturnType<typeof tokens>;
