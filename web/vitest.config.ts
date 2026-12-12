import { fileURLToPath, URL } from "node:url";
import react from "@vitejs/plugin-react";
import { defineConfig } from "vitest/config";

const rootReact = fileURLToPath(new URL("./node_modules/react", import.meta.url));
const rootReactDom = fileURLToPath(new URL("./node_modules/react-dom", import.meta.url));

// Mirrors `vite.config.ts`: the app defines only the `@ui` alias, so tests use
// the same one (plus relative imports) rather than inventing a second scheme.
export default defineConfig({
  plugins: [react()],
  resolve: {
    // Same dedupe as `vite.config.ts`: `@ui` sources must share the app's React
    // instance or hooks fail ("Cannot read properties of null (reading 'useMemo')").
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
      "@ui": fileURLToPath(new URL("./ui-components/src", import.meta.url)),
      react: rootReact,
      "react/jsx-runtime": `${rootReact}/jsx-runtime.js`,
      "react/jsx-dev-runtime": `${rootReact}/jsx-dev-runtime.js`,
      "react-dom": rootReactDom,
      "react-dom/client": `${rootReactDom}/client.js`,
    },
  },
  test: {
    environment: "jsdom",
    setupFiles: ["./src/test/setup.ts"],
    include: ["src/**/*.test.{ts,tsx}"],
    restoreMocks: true,
    clearMocks: true,
  },
});
