import { createContext, type ReactNode, useContext, useMemo, useState } from "react";

const EMPTY_SECTIONS: ReadonlySet<string> = new Set();

interface SettingsDraftContextValue {
  /** Config sections with unsaved edits, reported by the Settings page. */
  dirtySections: ReadonlySet<string>;
  reportDirtySections: (sections: ReadonlySet<string>) => void;
}

const SettingsDraftContext = createContext<SettingsDraftContextValue | null>(null);

/**
 * Shares the Settings page draft state with the app shell so the sidebar can
 * mark sections that hold unsaved edits while the user is viewing another one.
 */
export function SettingsDraftProvider({ children }: { children: ReactNode }) {
  const [dirtySections, setDirtySections] = useState<ReadonlySet<string>>(EMPTY_SECTIONS);
  const value = useMemo(
    () => ({ dirtySections, reportDirtySections: setDirtySections }),
    [dirtySections],
  );
  return <SettingsDraftContext.Provider value={value}>{children}</SettingsDraftContext.Provider>;
}

/** Safe outside the provider (login/setup shells): nothing is dirty. */
export function useSettingsDraft(): SettingsDraftContextValue {
  return (
    useContext(SettingsDraftContext) ?? {
      dirtySections: EMPTY_SECTIONS,
      reportDirtySections: () => undefined,
    }
  );
}
