import { spawn } from "node:child_process";
import { fileURLToPath } from "node:url";
import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

const projectRoot = fileURLToPath(new URL("..", import.meta.url));

// Starts the Python router API alongside the dev server and stops it with it.
// The API holds the OpenRouter key, so the key never reaches the browser.
function routerApi() {
  return {
    name: "router-api",
    apply: "serve",
    configureServer(server) {
      const api = spawn(
        `${projectRoot}.venv/bin/python`,
        ["-u", `${projectRoot}scripts/router_api.py`],
        { cwd: projectRoot, stdio: "inherit" },
      );
      const stop = () => api.kill();
      server.httpServer?.once("close", stop);
      process.once("exit", stop);
    },
  };
}

export default defineConfig({
  plugins: [react(), routerApi()],
  server: {
    host: "127.0.0.1",
    port: 5173,
    strictPort: true,
    proxy: { "/api": "http://127.0.0.1:8001" },
  },
});
