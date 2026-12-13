import { fileURLToPath } from "node:url";
import tailwindcss from "@tailwindcss/vite";
import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";
import { dedupeResolveConfig } from "./ui-components/tooling/dedupe.mjs";
import { sharedIconsPlugin } from "./ui-components/tooling/shared-icons.mjs";
import { themeInitPlugin } from "./ui-components/tooling/theme-init.mjs";

// Docs Markdown lives in the repo's docs/content/ directory (outside web/), so
// the dev server needs permission to read one level up.
const repoRoot = fileURLToPath(new URL("..", import.meta.url));
const uiRoot = fileURLToPath(new URL("./ui-components/src", import.meta.url));
const iconsDir = fileURLToPath(new URL("./icons", import.meta.url));
const peerResolve = dedupeResolveConfig(fileURLToPath(new URL("./node_modules", import.meta.url)));

export default defineConfig({
  plugins: [
    themeInitPlugin({ storageKey: "mcp-gateway:theme" }),
    sharedIconsPlugin({ iconsDir, publicDir: false }),
    react(),
    tailwindcss(),
  ],
  publicDir: false,
  resolve: {
    // "sonner" is added host-side: the library PEER_DEDUPE omits it, and the
    // submodule's own node_modules/sonner would otherwise bundle as a second
    // copy beside the host's (library Toaster and host toast.* must share one
    // store). Tracked for an upstream PEER_DEDUPE fix in a later library wave.
    dedupe: ["sonner", ...peerResolve.dedupe],
    // Merge the peer-dedupe aliases with the host's @ui alias (prefix form, so
    // '@ui/...' subpath imports keep resolving into the submodule source).
    alias: [...peerResolve.alias, { find: "@ui", replacement: uiRoot }],
  },
  server: {
    port: 5173,
    host: "127.0.0.1",
    fs: { allow: [repoRoot] },
  },
  build: {
    outDir: "dist",
    sourcemap: false,
  },
});
