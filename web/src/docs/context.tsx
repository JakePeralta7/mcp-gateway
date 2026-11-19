import { createContext, useContext, useEffect, useState, type ReactNode } from "react";

interface InstanceUrlContextValue {
  baseUrl: string;
}

const InstanceUrlContext = createContext<InstanceUrlContextValue | null>(null);

export function useInstanceUrl(): string {
  const ctx = useContext(InstanceUrlContext);
  if (!ctx) return "";
  return ctx.baseUrl;
}

export function InstanceUrlProvider({ children }: { children: ReactNode }) {
  const [baseUrl, setBaseUrl] = useState("");

  useEffect(() => {
    // Use the current origin (scheme + host + port)
    setBaseUrl(window.location.origin);
  }, []);

  return (
    <InstanceUrlContext.Provider value={{ baseUrl }}>
      {children}
    </InstanceUrlContext.Provider>
  );
}