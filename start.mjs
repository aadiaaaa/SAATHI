import fs from "node:fs";
import path from "node:path";
import { spawn } from "node:child_process";
import { fileURLToPath } from "node:url";

const rootDir = path.dirname(fileURLToPath(import.meta.url));
const backendDir = path.join(rootDir, "backend");
const frontendDir = path.join(rootDir, "frontend");
const isWin = process.platform === "win32";

const venvPython = path.join(
  backendDir,
  ".venv",
  isWin ? "Scripts" : "bin",
  isWin ? "python.exe" : "python"
);
const pythonCmd = fs.existsSync(venvPython) ? venvPython : isWin ? "python" : "python3";
const npmCmd = isWin ? "npm.cmd" : "npm";

console.log(`[SAATHI] Starting backend (${pythonCmd} -m uvicorn main:app --host 127.0.0.1 --port 8000)...`);
const backend = spawn(
  pythonCmd,
  ["-m", "uvicorn", "main:app", "--host", "127.0.0.1", "--port", "8000"],
  { cwd: backendDir, stdio: "inherit" }
);

console.log("[SAATHI] Starting frontend (npm run dev)...");
const frontend = spawn(
  npmCmd,
  ["run", "dev"],
  { cwd: frontendDir, stdio: "inherit", shell: isWin }
);

function shutdown(signal = "SIGTERM") {
  for (const child of [backend, frontend]) {
    if (!child || child.killed) continue;
    try {
      child.kill(signal);
    } catch {
      // Ignore child kill errors on shutdown
    }
  }
}

process.on("SIGINT", () => {
  shutdown("SIGINT");
  process.exit(0);
});

process.on("SIGTERM", () => {
  shutdown("SIGTERM");
  process.exit(0);
});

backend.on("exit", (code) => {
  if (code !== null && code !== 0) {
    console.error(`[SAATHI] Backend exited with code ${code}`);
    shutdown("SIGTERM");
    process.exit(code);
  }
});

frontend.on("exit", (code) => {
  if (code !== null && code !== 0) {
    console.error(`[SAATHI] Frontend exited with code ${code}`);
    shutdown("SIGTERM");
    process.exit(code);
  }
});
