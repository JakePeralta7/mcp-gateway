import { fileURLToPath } from "node:url";
// Relative into node_modules on purpose: Vite's config loader externalizes bare
// specifiers, and the package's tooling/theme-init.mjs imports src/theme-init.ts,
// which Node cannot type-strip under node_modules. A relative import is bundled.
import { createHostViteConfig } from "./node_modules/@jakeperalta7/ui-components/tooling/host-vite.mjs";
import tailwindcss from "@tailwindcss/vite";
import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

// Docs Markdown lives in the repo's docs/content/ directory (outside web/), so
// the dev server needs permission to read one level up.
const repoRoot = fileURLToPath(new URL("..", import.meta.url));
const webDir = (p: string) => fileURLToPath(new URL(p, import.meta.url));

// Shared host shell (shared-icons + theme-init plugins, peer dedupe, '@ui'
// prefix alias, dist defaults) from the installed @jakeperalta7/ui-components
// package; gateway-specific values are the factory parameters below.
// uiSource and nodeModulesDir are passed explicitly because the package is
// installed under web/node_modules, not the submodule layout the factory
// defaults assume. Plugin order normalizes to shared-icons before theme-init
// (previously theme-init first; the two plugins emit disjoint files, and the
// adoption build diff confirms the swap changes nothing else — only the
// intended color-scheme meta line differs).
//
// Recorded legacy-key exception: the theme storage key stays
// "mcp-gateway:theme" instead of the canonical "ui-components:theme". The
// shipped themeInitScript/themeInitPlugin accept a single storage key with
// no legacy read-fallback, so renaming here would make the pre-paint
// script ignore every stored preference and diverge from src/lib/theme.ts
// and the toaster, which use the same key. Retention is the exception
// documented in ui-components tooling/theme-snippet.html; in index.html
// only the color-scheme meta is new. publicDir: false is the gateway
// shape (no host public dir; the icons plugin emits the shared SVGs).
export default defineConfig(
  createHostViteConfig({
    iconsDir: webDir("./icons"),
    uiSource: webDir("./node_modules/@jakeperalta7/ui-components/src"),
    nodeModulesDir: webDir("./node_modules"),
    publicDir: false,
    theme: { storageKey: "mcp-gateway:theme" },
    server: {
      port: 5173,
      host: "127.0.0.1",
      fs: { allow: [repoRoot] },
    },
    // Spread: react()/tailwindcss() return plugin arrays and the shipped
    // factory typing is Plugin[] (Vite itself flattens either form).
    plugins: [...react(), ...tailwindcss()],
    aliasStyle: "prefix",
  }),
);
