import { defineConfig } from "vite";

// The page records which commit it was built from; the e2e tests compare it with the commit under test.
const commit = process.env.GITHUB_SHA ?? "local";

export default defineConfig({
  plugins: [
    {
      name: "build-commit",
      transformIndexHtml: (html) => html.replace("__BUILD_COMMIT__", commit),
    },
  ],
  test: {
    include: ["tests/**/*.test.js"],
    coverage: {
      provider: "v8",
      include: ["src/**/*.js"],
      exclude: ["src/main.js", "src/offers.js"],
      reporter: ["text", "json-summary", "html"],
    },
  },
});
