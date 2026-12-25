import { useIsDark as useSharedIsDark, useTheme as useSharedTheme } from "@ui/hooks/useTheme";

export type { ThemePreference } from "@ui/theme-init";

/** Gateway keeps its historical storage key while using the shared theme engine. */
export const THEME_STORAGE_KEY = "mcp-gateway:theme";

const themeOptions = { storageKey: THEME_STORAGE_KEY };

/** Shared theme state, exposed through the gateway's existing hook shape. */
export function useTheme() {
  const { theme, isDark, setTheme, toggleTheme } = useSharedTheme(themeOptions);
  return {
    preference: theme,
    theme,
    isDark,
    setPreference: setTheme,
    setTheme,
    toggle: toggleTheme,
    toggleTheme,
  };
}

/** Shared resolved dark-mode state, scoped to the gateway's theme storage key. */
export function useIsDark(): boolean {
  return useSharedIsDark(themeOptions);
}
