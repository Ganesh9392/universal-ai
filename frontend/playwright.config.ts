import { defineConfig } from "@playwright/test";

// Starts a fresh backend (SQLite in a temp file, worker in-process, rules provider) and the built frontend.
const py = process.platform === "win32" ? "..\\backend\\.venv\\Scripts\\python" : "../backend/.venv/bin/python";
const db = process.env.E2E_DB ?? "sqlite:///./e2e-data/e2e.db";

export default defineConfig({
  testDir: "./e2e",
  timeout: 60_000,
  workers: 1,
  // Uses the locally installed Microsoft Edge (no browser download). Set PW_CHANNEL=chromium to use bundled Chromium.
  use: { baseURL: "http://127.0.0.1:4173", trace: "retain-on-failure", channel: process.env.PW_CHANNEL ?? "msedge" },
  webServer: [
    {
      command: `${py} -m uvicorn app.main:app --port 8000 --app-dir ../backend`,
      url: "http://127.0.0.1:8000/api/v1/health/live",
      // HOSTED_LLM_API_KEY / ANTHROPIC_API_KEY blanked: e2e runs on the deterministic rules engine, never a paid/limited API.
      env: { DATABASE_URL: db, OBJECT_STORAGE_DIR: "./e2e-data/objects", RUN_WORKER_IN_API: "true", HOSTED_LLM_API_KEY: "", ANTHROPIC_API_KEY: "" },
      reuseExistingServer: false,
      timeout: 60_000,
    },
    { command: "npx vite preview --host 127.0.0.1 --port 4173 --strictPort", url: "http://127.0.0.1:4173", reuseExistingServer: false },
  ],
});
