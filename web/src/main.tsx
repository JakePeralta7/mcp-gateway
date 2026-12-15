import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import "./styles/index.css";
import { App } from "./App";
import { installVitePreloadErrorHandler } from "./preloadError";

// Reload once on a stale-chunk preload error after a deploy (guarded
// against reload loops; see preloadError.ts). Registered before
// createRoot, outside any StrictMode double-invoke.
installVitePreloadErrorHandler();

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <App />
  </StrictMode>,
);
