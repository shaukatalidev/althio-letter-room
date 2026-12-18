import tailwindcss from "@tailwindcss/vite";
import react from "@vitejs/plugin-react";
import { defineConfig } from "vitest/config";

// The desk API runs on :8000 (python -m letter_room.devstack). Proxying keeps the browser
// on one origin, so SSE and fetch need no CORS.
export default defineConfig({
  plugins: [react(), tailwindcss()],
  server: {
    port: 5173,
    proxy: { "/api": { target: process.env.DESK_API ?? "http://127.0.0.1:8000" } },
  },
  test: { environment: "jsdom" },
});
