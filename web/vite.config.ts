import { readdirSync, readFileSync } from "node:fs";
import { basename, join } from "node:path";
import { fileURLToPath } from "node:url";
import tailwindcss from "@tailwindcss/vite";
import react from "@vitejs/plugin-react";
import { defineConfig, type Plugin } from "vite";
import { themeInitScript } from "./ui-components/src/theme-init.ts";

const THEME_STORAGE_KEY = "mcp-gateway:theme";

/** Injects the shared pre-paint theme bootstrap with the gateway's storage key. */
function gatewayThemeInit() {
  return {
    name: "gateway-theme-init",
    transformIndexHtml(html: string) {
      const script = `<script>${themeInitScript({ storageKey: THEME_STORAGE_KEY })}</script>`;
      return html.replace("<!-- theme-init -->", script);
    },
  };
}

// Docs Markdown lives in the repo's docs/content/ directory (outside web/), so
// the dev server needs permission to read one level up.
const repoRoot = fileURLToPath(new URL("..", import.meta.url));
const uiRoot = fileURLToPath(new URL("./ui-components/src", import.meta.url));
const iconsDir = fileURLToPath(new URL("./icons", import.meta.url));
const rootReact = fileURLToPath(new URL("./node_modules/react", import.meta.url));
const rootReactDom = fileURLToPath(new URL("./node_modules/react-dom", import.meta.url));

/**
 * Serves and emits only the SVGs from the shared icons submodule. Using the
 * built-in `publicDir` would copy the submodule's `.git` directory and docs
 * into `dist`, which is both slow and unsafe on Windows.
 */
function sharedIcons(dir: string): Plugin {
  const svgFiles = () => readdirSync(dir).filter((file) => file.endsWith(".svg"));

  return {
    name: "shared-icons",
    configureServer(server) {
      server.middlewares.use((req, res, next) => {
        if (!req.url) return next();
        let pathname: string;
        try {
          pathname = decodeURIComponent(req.url.split("?")[0]);
        } catch {
          return next();
        }
        if (!pathname.startsWith("/") || !pathname.endsWith(".svg")) return next();
        const name = pathname.slice(1);
        if (name !== basename(name)) return next();
        try {
          const svg = readFileSync(join(dir, name));
          res.setHeader("Content-Type", "image/svg+xml");
          res.end(svg);
        } catch {
          next();
        }
      });
    },
    generateBundle() {
      for (const file of svgFiles()) {
        this.emitFile({ type: "asset", fileName: file, source: readFileSync(join(dir, file)) });
      }
    },
  };
}

export default defineConfig({
  plugins: [gatewayThemeInit(), sharedIcons(iconsDir), react(), tailwindcss()],
  publicDir: false,
  resolve: {
    // Sources imported from the ui-components submodule resolve their peer deps
    // from the submodule's own node_modules unless explicitly deduped; a second
    // React copy breaks hooks (e.g. "Cannot read properties of null (reading 'useId')").
    dedupe: [
      "react",
      "react-dom",
      "@radix-ui/react-dialog",
      "@radix-ui/react-dropdown-menu",
      "@radix-ui/react-popover",
      "@radix-ui/react-slot",
      "@radix-ui/react-switch",
      "lucide-react",
    ],
    alias: {
      "@ui": uiRoot,
      react: rootReact,
      "react/jsx-runtime": `${rootReact}/jsx-runtime.js`,
      "react/jsx-dev-runtime": `${rootReact}/jsx-dev-runtime.js`,
      "react-dom": rootReactDom,
      "react-dom/client": `${rootReactDom}/client.js`,
    },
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
