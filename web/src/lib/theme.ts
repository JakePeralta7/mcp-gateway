import { useCallback, useEffect, useMemo, useState } from "react";

export type ThemePreference = "system" | "light" | "dark";

const STORAGE_KEY = "mcp-gateway:theme";

function systemPrefersDark(): boolean {
  return window.matchMedia("(prefers-color-scheme: dark)").matches;
}

function resolveDark(pref: ThemePreference): boolean {
  return pref === "dark" || (pref === "system" && systemPrefersDark());
}

function readPreference(): ThemePreference {
  try {
    const stored = localStorage.getItem(STORAGE_KEY);
    if (stored === "light" || stored === "dark" || stored === "system") {
      return stored;
    }
  } catch {
    /* ignore */
  }
  return "system";
}

export function useTheme() {
  const [preference, setPreference] = useState<ThemePreference>(readPreference);

  useEffect(() => {
    document.documentElement.classList.toggle("dark", resolveDark(preference));
    try {
      localStorage.setItem(STORAGE_KEY, preference);
    } catch {
      /* ignore */
    }
  }, [preference]);

  useEffect(() => {
    const media = window.matchMedia("(prefers-color-scheme: dark)");
    const onChange = () => {
      setPreference((prev) => {
        if (prev === "system") {
          document.documentElement.classList.toggle("dark", media.matches);
        }
        return prev;
      });
    };
    media.addEventListener("change", onChange);
    return () => media.removeEventListener("change", onChange);
  }, []);

  const toggle = useCallback(() => {
    setPreference((prev) =>
      resolveDark(prev) ? "light" : "dark",
    );
  }, []);

  return useMemo(() => ({ preference, setPreference, toggle }), [preference, toggle]);
}

/**
 * Resolved theme ("light" | "dark") after applying the system preference.
 * Tracks the `dark` class on <html> so components such as Monaco can follow
 * the same theme as the rest of the app.
 */
export function useIsDark(): boolean {
  const [dark, setDark] = useState(() =>
    typeof document === "undefined" ? false : document.documentElement.classList.contains("dark"),
  );

  useEffect(() => {
    const el = document.documentElement;
    const observer = new MutationObserver(() => {
      setDark(el.classList.contains("dark"));
    });
    observer.observe(el, { attributes: true, attributeFilter: ["class"] });
    setDark(el.classList.contains("dark"));
    return () => observer.disconnect();
  }, []);

  return dark;
}

