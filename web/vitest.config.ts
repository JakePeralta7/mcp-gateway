import { fileURLToPath } from "node:url";
import { createHostVitestConfig } from "@jakeperalta7/ui-components/tooling/vitest.mjs";
import react from "@vitejs/plugin-react";
import { defineConfig } from "vitest/config";

const webDir = (p: string) => fileURLToPath(new URL(p, import.meta.url));

// Mirrors vite.config.ts: the app defines only the @ui alias (prefix form),
// so tests use the same one via the shared ui-components Vitest fragment.
// The fragment defaults are exactly this host's previous test options
// (jsdom, src/test/setup.ts, src test glob, restore/clear mocks). The source
// and node_modules paths are explicit because the package is installed under
// web/node_modules, not the submodule layout the fragment defaults assume.
export default defineConfig(
  createHostVitestConfig({
    plugins: [...react()],
    uiSource: webDir("./node_modules/@jakeperalta7/ui-components/src"),
    nodeModulesDir: webDir("./node_modules"),
    aliasStyle: "prefix",
  }),
);
