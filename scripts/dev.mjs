// `npm run dev`: starts Ollama (if needed), the API and the UI, and stops what it started.
import { spawn } from "node:child_process";
import { existsSync, realpathSync } from "node:fs";
import { connect } from "node:net";
import path from "node:path";
import { fileURLToPath } from "node:url";

const API_PORT = 8000;
const UI_PORT = 5173;
const OLLAMA_URL = "http://127.0.0.1:11434/api/version";
const API_URL = `http://127.0.0.1:${API_PORT}/openapi.json`;
const OLLAMA_WAIT_MS = 15_000;
const API_WAIT_MS = 30_000;
const STOP_WAIT_MS = 5_000;
const POLL_MS = 500;
// stdin is not shared: on a terminal Vite would put it in raw mode and swallow Ctrl+C.
const SHOW_OUTPUT = ["ignore", "inherit", "inherit"];

function someoneListens(port, host) {
  return new Promise((resolve) => {
    const socket = connect({ port, host });
    const finish = (answer) => {
      socket.destroy();
      resolve(answer);
    };
    socket.setTimeout(1_000, () => finish(false));
    socket.once("connect", () => finish(true));
    socket.once("error", () => finish(false));
  });
}

/** Connects instead of binding: on Windows a bind can succeed next to another listener. */
export async function isPortFree(port) {
  const answers = await Promise.all(["127.0.0.1", "::1"].map((host) => someoneListens(port, host)));
  return !answers.includes(true);
}

/** Runs the whole session and resolves with the exit code. Every outside effect is injected. */
export async function runDev({ spawn, fetch, isPortFree, exists, log, sleep, now, platform, root, signal }) {
  const ui = path.join(root, "ui");
  const vite = path.join(ui, "node_modules", "vite", "bin", "vite.js");
  if (!exists(vite)) {
    log("O Vite da interface não está instalado. Rode: npm install --prefix ui");
    return 1;
  }
  for (const port of [API_PORT, UI_PORT]) {
    if (!(await isPortFree(port))) {
      log(`A porta ${port} está ocupada. Encerre o processo que a usa e tente de novo.`);
      return 1;
    }
  }

  const started = [];
  const start = (name, command, args, options) => {
    const child = spawn(command, args, options);
    const entry = { name, child, running: true };
    entry.ended = new Promise((resolve) => {
      const end = () => {
        entry.running = false;
        resolve(entry);
      };
      child.once("exit", end);
      child.on("error", (error) => {
        if (child.pid !== undefined) return; // a failed kill, the process is still there
        log(`Não foi possível iniciar ${name}: ${error.message}`);
        end();
      });
    });
    started.push(entry);
    return entry;
  };

  const answers = async (url) => {
    try {
      return (await fetch(url, { signal: AbortSignal.timeout(2_000) })).ok;
    } catch {
      return false;
    }
  };
  const waitFor = async (url, timeoutMs, entry) => {
    const deadline = now() + timeoutMs;
    while (entry.running && !signal.aborted) {
      if (await answers(url)) return true;
      if (now() >= deadline) break;
      await sleep(POLL_MS);
    }
    return false;
  };

  const kill = ({ child }) => {
    if (platform !== "win32") return child.kill();
    // /T also ends the processes it started.
    const killer = spawn("taskkill", ["/PID", String(child.pid), "/T", "/F"], { stdio: "ignore" });
    killer.on("error", () => child.kill());
  };
  const stopAll = async () => {
    const running = started.filter((entry) => entry.running);
    running.forEach(kill);
    const deadline = now() + STOP_WAIT_MS;
    while (running.some((entry) => entry.running) && now() < deadline) await sleep(100);
  };

  try {
    if (!(await answers(OLLAMA_URL))) {
      const ollama = start("Ollama", "ollama", ["serve"], { stdio: "ignore" });
      if (!(await waitFor(OLLAMA_URL, OLLAMA_WAIT_MS, ollama)) && !signal.aborted) {
        log("Aviso: o Ollama ainda não respondeu. Seguindo sem esperar; se ele não subir, a IA local não vai funcionar.");
      }
    }
    if (signal.aborted) return 0;

    const api = start(
      "a API",
      "python",
      ["-m", "uvicorn", "web.api:app", "--host", "127.0.0.1", "--port", String(API_PORT)],
      { cwd: root, stdio: SHOW_OUTPUT },
    );
    const apiUp = await waitFor(API_URL, API_WAIT_MS, api);
    if (signal.aborted) return 0;
    if (!apiUp) {
      log("A API não respondeu. Veja o erro acima.");
      return 1;
    }

    const web = start("o Vite", process.execPath, [vite, "--port", String(UI_PORT), "--strictPort"], {
      cwd: ui,
      stdio: SHOW_OUTPUT,
    });
    log(`Freeflow pronto: http://localhost:${UI_PORT} (Ctrl+C encerra)`);

    const aborted = new Promise((resolve) => {
      if (signal.aborted) resolve();
      else signal.addEventListener("abort", () => resolve(), { once: true });
    });
    const fallen = await Promise.race([aborted, api.ended, web.ended]);
    if (signal.aborted) return 0;
    log(`Caiu ${fallen.name}; encerrando o resto.`);
    return 1;
  } finally {
    await stopAll();
  }
}

async function main() {
  const abort = new AbortController();
  for (const name of ["SIGINT", "SIGTERM"]) process.on(name, () => abort.abort());
  process.exitCode = await runDev({
    spawn,
    fetch: globalThis.fetch,
    isPortFree,
    exists: existsSync,
    log: (message) => console.log(message),
    sleep: (ms) => new Promise((resolve) => setTimeout(resolve, ms)),
    now: () => performance.now(),
    platform: process.platform,
    root: path.resolve(path.dirname(fileURLToPath(import.meta.url)), ".."),
    signal: abort.signal,
  });
}

if (process.argv[1] !== undefined && realpathSync(process.argv[1]) === fileURLToPath(import.meta.url)) {
  await main();
}
