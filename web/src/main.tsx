import { installVitePreloadErrorHandler } from "@jakeperalta7/ui-components/lib/preloadError";
import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import "./styles/index.css";
import { App } from "./App";

// Reload once on a stale-chunk preload error after a deploy. The shared
// helper keeps the anti-loop guard (10s) in sessionStorage under this app's
// key. Registered before createRoot, outside any StrictMode double-invoke.
installVitePreloadErrorHandler({ storageKey: "mcp-gateway:vite-preload-error-reload-at" });

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <App />
  </StrictMode>,
);
