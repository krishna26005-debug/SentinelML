import { fileURLToPath } from "node:url";

import { defineConfig } from "vitest/config";

// Unit tests for pure browser-side helpers. Playwright specs live in e2e/ and are excluded.
export default defineConfig({
  resolve: { alias: { "@": fileURLToPath(new URL("./src", import.meta.url)) } },
  test: { environment: "node", include: ["src/**/*.test.ts"] },
});
