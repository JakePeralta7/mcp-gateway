import { fileURLToPath, URL } from "node:url";
import react from "@vitejs/plugin-react";
import { defineConfig } from "vitest/config";
import { dedupeResolveConfig } from "./ui-components/tooling/dedupe.mjs";

const peerResolve = dedupeResolveConfig(fileURLToPath(new URL("./node_modules", import.meta.url)));

// Mirrors vite.config.ts: the app defines only the @ui alias, so tests use
// the same one (plus relative imports) rather than inventing a second scheme.
export default defineConfig({
  plugins: [react()],
  resolve: {
    dedupe: peerResolve.dedupe,
    // Merge the peer-dedupe (react/react-dom) aliases with the host's @ui
    // alias, so neither set overwrites the other.
    alias: [
      ...peerResolve.alias,
      { find: "@ui", replacement: fileURLToPath(new URL("./ui-components/src", import.meta.url)) },
    ],
  },
  test: {
    environment: "jsdom",
    setupFiles: ["./src/test/setup.ts"],
    include: ["src/**/*.test.{ts,tsx}"],
    restoreMocks: true,
    clearMocks: true,
  },
});
