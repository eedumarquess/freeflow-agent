// Phase 1, item 5 (docs/plano_interface_web.md): `npm run dev`.
// Run with: node --test scripts/dev.test.mjs
//
// Interface expected from scripts/dev.mjs (importing it must start nothing):
//
//   runDev({ spawn, fetch, isPortFree, exists, log, sleep, now, platform, root, signal })
//       -> Promise<number>   resolves with the exit code when the whole session is over
//   isPortFree(port) -> Promise<boolean>   the real check, over node:net
//
// spawn(command, args, options) is node:child_process.spawn; fetch is the global one;
// exists is fs.existsSync; log(message) prints one line; sleep(ms) and now() are the only
// clock runDev may use to wait; platform is process.platform; root is the repository folder;
// signal is an AbortSignal, aborted on Ctrl+C.
//
// The fake sleep advances the fake clock as soon as it is called, so wait by polling
// (sleep(<= 500), then look at now()); a long sleep raced against something else would
// count as time spent.

import { test } from "node:test";
import assert from "node:assert/strict";
import { spawn as realSpawn } from "node:child_process";
import { EventEmitter } from "node:events";
import { createServer } from "node:net";
import path from "node:path";
import { PassThrough } from "node:stream";
import { fileURLToPath } from "node:url";

const load = () => import("./dev.mjs");

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..", "fake-root");
const UI = path.join(ROOT, "ui");
const VITE_JS = path.join(UI, "node_modules", "vite", "bin", "vite.js");
const OLLAMA_URL = "http://127.0.0.1:11434/api/version";
const API_URL = "http://127.0.0.1:8000/openapi.json";
const READY = "Freeflow pronto: http://localhost:5173 (Ctrl+C encerra)";
const LIMIT = { timeout: 10_000 };

const tick = () => new Promise((resolve) => setImmediate(resolve));

function fakeChild(pid) {
  const child = new EventEmitter();
  Object.assign(child, {
    pid,
    exitCode: null,
    signalCode: null,
    killed: false,
    stdout: new PassThrough(),
    stderr: new PassThrough(),
    unref() {},
  });
  child.exit = (code) => {
    if (child.exitCode !== null) return;
    child.exitCode = code;
    child.stdout.end();
    child.stderr.end();
    child.emit("exit", code, null);
    child.emit("close", code, null);
  };
  child.kill = () => {
    child.killed = true;
    setImmediate(() => child.exit(1));
    return true;
  };
  return child;
}

/** Every outside effect of runDev, faked. */
function world({
  platform = "win32",
  busyPorts = [],
  viteInstalled = true,
  ollama = "running", // "running" | "stopped" | "absent" | "silent"
  apiAnswersAfter = 2, // failed polls before /openapi.json answers; Infinity: never
} = {}) {
  const abort = new AbortController();
  const state = { clock: 0, nextPid: 1000, ollamaPolls: 0, apiPolls: 0 };
  const spawned = [];
  const logs = [];
  const events = [];
  const byName = (name) => spawned.find((entry) => entry.name === name);

  const spawn = (command, args = [], options = {}) => {
    let name = command;
    if (command === "python") name = "api";
    else if (command === process.execPath) name = "vite";
    const missing = command === "ollama" && ollama === "absent";
    const child = fakeChild(missing ? undefined : (state.nextPid += 1));
    spawned.push({ name, command, args, options, child, at: state.clock });
    events.push(`spawn:${name}`);
    if (missing) {
      setImmediate(() =>
        child.emit("error", Object.assign(new Error("spawn ollama ENOENT"), { code: "ENOENT" })),
      );
    } else if (command === "taskkill") {
      const pid = Number(args[args.indexOf("/PID") + 1]);
      setImmediate(() => {
        spawned.find((entry) => entry.child.pid === pid)?.child.exit(1);
        child.exit(0);
      });
    } else {
      setImmediate(() => child.emit("spawn"));
    }
    return child;
  };

  const ok = () => ({ ok: true, status: 200, json: async () => ({}), text: async () => "" });
  const refused = () => Object.assign(new TypeError("fetch failed"), { code: "ECONNREFUSED" });

  const fetch = async (url) => {
    await tick();
    const target = String(url);
    if (target === OLLAMA_URL) {
      const started = byName("ollama") && ollama === "stopped";
      if (ollama === "running" || (started && ++state.ollamaPolls > 2)) {
        events.push("ollama:up");
        return ok();
      }
      throw refused();
    }
    if (target === API_URL) {
      const api = byName("api");
      if (api && api.child.exitCode === null && ++state.apiPolls > apiAnswersAfter) {
        events.push("api:up");
        return ok();
      }
      throw refused();
    }
    throw new Error(`unexpected request: ${target}`);
  };

  const deps = {
    spawn,
    fetch,
    platform,
    root: ROOT,
    signal: abort.signal,
    isPortFree: async (port) => !busyPorts.includes(port),
    exists: (file) => viteInstalled || !String(file).replaceAll("\\", "/").includes("node_modules/vite"),
    log: (message) => logs.push(String(message)),
    now: () => state.clock,
    sleep: async (ms) => {
      state.clock += ms;
      await tick();
    },
  };

  /** True when runDev terminated that process the way the platform requires. */
  const terminated = (name) => {
    const entry = byName(name);
    assert.ok(entry, `${name} was never started`);
    if (platform !== "win32") return entry.child.killed;
    return spawned.some(
      (call) =>
        call.command === "taskkill" &&
        JSON.stringify(call.args.map(String)) === JSON.stringify(["/PID", String(entry.child.pid), "/T", "/F"]),
    );
  };

  return {
    deps,
    abort,
    spawned,
    logs,
    events,
    state,
    byName,
    terminated,
    names: () => spawned.map((entry) => entry.name).filter((name) => name !== "taskkill"),
    kills: () => spawned.filter((entry) => entry.command === "taskkill"),
    output: () => logs.join("\n"),
  };
}

async function until(condition, what) {
  const deadline = Date.now() + 3_000;
  while (!condition()) {
    assert.ok(Date.now() < deadline, `timed out waiting for ${what}`);
    await tick();
  }
}

/** Starts the session and waits for the "ready" line. */
async function ready(env) {
  const { runDev } = await load();
  const session = { code: undefined };
  session.done = runDev(env.deps).then((code) => (session.code = code));
  await until(() => env.logs.includes(READY) || session.code !== undefined, "the ready message");
  assert.equal(session.code, undefined, `runDev ended early:\n${env.output()}`);
  return session;
}

async function stop(env, session) {
  env.abort.abort();
  await until(() => session.code !== undefined, "runDev to finish after Ctrl+C");
  return session.code;
}

test("importing dev.mjs starts nothing", LIMIT, async () => {
  // A child process with spawn and fetch trapped: a wrong module cannot launch real servers here.
  const moduleUrl = new URL("./dev.mjs", import.meta.url).href;
  const script = `
    const childProcess = require("node:child_process");
    const calls = [];
    for (const name of ["spawn", "spawnSync", "exec", "execFile", "execSync", "execFileSync", "fork"]) {
      childProcess[name] = () => { calls.push(name); throw new Error("blocked"); };
    }
    require("node:module").syncBuiltinESMExports();
    globalThis.fetch = async () => { calls.push("fetch"); throw new Error("blocked"); };
    import(${JSON.stringify(moduleUrl)}).then(
      () => setTimeout(() => { process.stdout.write(JSON.stringify(calls)); process.exit(0); }, 300),
      (error) => { process.stderr.write(String(error)); process.exit(1); },
    );
  `;
  const child = realSpawn(process.execPath, ["-e", script], { timeout: 5_000 });
  let stdout = "";
  let stderr = "";
  child.stdout.on("data", (chunk) => (stdout += chunk));
  child.stderr.on("data", (chunk) => (stderr += chunk));
  const code = await new Promise((resolve) => child.on("close", resolve));

  assert.equal(code, 0, stderr);
  assert.equal(stdout, "[]");
});

test("without Vite installed it says how to install it and exits 1", LIMIT, async () => {
  const { runDev } = await load();
  const env = world({ viteInstalled: false });

  assert.equal(await runDev(env.deps), 1);
  assert.match(env.output(), /npm install --prefix ui/);
  assert.deepEqual(env.spawned, []);
});

for (const [busy, free] of [
  [8000, 5173],
  [5173, 8000],
]) {
  test(`with port ${busy} busy it names it, exits 1 and touches no process`, LIMIT, async () => {
    const { runDev } = await load();
    const env = world({ busyPorts: [busy], ollama: "stopped" });

    assert.equal(await runDev(env.deps), 1);
    assert.match(env.output(), new RegExp(String(busy)));
    assert.doesNotMatch(env.output(), new RegExp(String(free)));
    assert.deepEqual(env.spawned, []);
  });
}

test("starts the API, waits for it, then Vite, and announces the address", LIMIT, async () => {
  const env = world({ apiAnswersAfter: 5 });
  const session = await ready(env);

  const api = env.byName("api");
  assert.deepEqual(api.args, ["-m", "uvicorn", "web.api:app", "--host", "127.0.0.1", "--port", "8000"]);
  assert.equal(path.resolve(api.options.cwd), ROOT);

  const vite = env.byName("vite");
  assert.equal(path.resolve(vite.options.cwd), UI);
  assert.equal(path.resolve(UI, vite.args[0]), VITE_JS);
  assert.deepEqual(vite.args.slice(1), ["--port", "5173", "--strictPort"]);

  assert.ok(env.events.indexOf("api:up") < env.events.indexOf("spawn:vite"), env.events.join(" "));
  assert.deepEqual(env.names(), ["api", "vite"], "nothing else is started, not even a browser");
  assert.equal(await stop(env, session), 0);
});

test("an Ollama already running is neither started nor stopped", LIMIT, async () => {
  const env = world({ ollama: "running" });
  const session = await ready(env);

  assert.equal(await stop(env, session), 0);
  assert.equal(env.byName("ollama"), undefined);
  assert.equal(env.kills().length, 2, "only the API and Vite");
  assert.ok(env.terminated("api"));
  assert.ok(env.terminated("vite"));
});

test("a stopped Ollama is started, waited for, and stopped at the end", LIMIT, async () => {
  const env = world({ ollama: "stopped" });
  const session = await ready(env);

  assert.deepEqual(env.byName("ollama").args, ["serve"]);
  assert.ok(env.events.indexOf("ollama:up") < env.events.indexOf("spawn:api"), env.events.join(" "));
  assert.equal(await stop(env, session), 0);
  assert.ok(env.terminated("ollama"));
  assert.ok(env.terminated("api"));
  assert.ok(env.terminated("vite"));
});

test("an Ollama that is not installed only warns", LIMIT, async () => {
  const env = world({ ollama: "absent" });
  const session = await ready(env);

  assert.match(env.output(), /ollama/i);
  assert.deepEqual(env.names(), ["ollama", "api", "vite"]);
  assert.ok(env.byName("api").at < 1_000, "there is nothing to wait for");
  assert.equal(await stop(env, session), 0);
  assert.equal(env.kills().length, 2, "only the API and Vite");
});

test("an Ollama that never answers is waited for 15 s at most", LIMIT, async () => {
  const env = world({ ollama: "silent" });
  const session = await ready(env);

  const waited = env.byName("api").at;
  assert.ok(waited >= 14_000 && waited <= 16_000, `waited ${waited} ms`);
  assert.match(env.output(), /ollama/i);
  assert.equal(await stop(env, session), 0);
  assert.ok(env.terminated("ollama"));
});

test("an API that never answers is given up after 30 s", LIMIT, async () => {
  const { runDev } = await load();
  const env = world({ apiAnswersAfter: Infinity });

  assert.equal(await runDev(env.deps), 1);
  assert.ok(env.state.clock >= 29_000 && env.state.clock <= 31_000, `waited ${env.state.clock} ms`);
  assert.ok(env.terminated("api"));
  assert.equal(env.byName("vite"), undefined);
});

for (const [fallen, other] of [
  ["api", "vite"],
  ["vite", "api"],
]) {
  test(`when ${fallen} falls, ${other} and the Ollama it started are stopped`, LIMIT, async () => {
    const env = world({ ollama: "stopped" });
    const session = await ready(env);

    env.byName(fallen).child.exit(3);

    await until(() => session.code !== undefined, "runDev to finish");
    assert.equal(session.code, 1);
    assert.ok(env.terminated(other));
    assert.ok(env.terminated("ollama"));
  });

  test(`when ${fallen} falls, an Ollama that was already running stays`, LIMIT, async () => {
    const env = world({ ollama: "running" });
    const session = await ready(env);

    env.byName(fallen).child.exit(0);

    await until(() => session.code !== undefined, "runDev to finish");
    assert.equal(session.code, 1);
    assert.ok(env.terminated(other));
    assert.equal(env.byName("ollama"), undefined);
  });
}

test("when the API falls while starting, Vite is never started", LIMIT, async () => {
  const { runDev } = await load();
  const env = world({ ollama: "stopped", apiAnswersAfter: Infinity });
  let code;
  runDev(env.deps).then((value) => (code = value));
  await until(() => env.byName("api"), "the API to be started");

  env.byName("api").child.exit(1);

  await until(() => code !== undefined, "runDev to finish");
  assert.equal(code, 1);
  assert.equal(env.byName("vite"), undefined);
  assert.ok(env.terminated("ollama"));
  assert.ok(env.state.clock < 30_000, "it must not keep waiting for a dead process");
});

test("Ctrl+C while the API is starting stops what was started", LIMIT, async () => {
  const { runDev } = await load();
  const env = world({ ollama: "stopped", apiAnswersAfter: Infinity });
  let code;
  runDev(env.deps).then((value) => (code = value));
  await until(() => env.byName("api"), "the API to be started");

  env.abort.abort();

  await until(() => code !== undefined, "runDev to finish");
  assert.equal(code, 0);
  assert.equal(env.byName("vite"), undefined);
  assert.ok(env.terminated("api"));
  assert.ok(env.terminated("ollama"));
  assert.ok(!env.logs.includes(READY));
});

test("outside Windows the processes are killed without taskkill", LIMIT, async () => {
  const env = world({ platform: "linux", ollama: "stopped" });
  const session = await ready(env);

  assert.equal(await stop(env, session), 0);
  assert.deepEqual(env.kills(), []);
  for (const name of ["api", "vite", "ollama"]) assert.ok(env.terminated(name), name);
});

test("the Ollama it started falling does not end the session", LIMIT, async () => {
  const env = world({ ollama: "stopped" });
  const session = await ready(env);

  env.byName("ollama").child.exit(1);
  for (let turn = 0; turn < 50; turn += 1) await tick();

  assert.equal(session.code, undefined);
  assert.deepEqual(env.kills(), []);
  assert.equal(await stop(env, session), 0);
});

for (const host of ["127.0.0.1", "::1"]) {
  // Vite listens on "localhost", which may resolve to either address.
  test(`isPortFree sees a listener on ${host}`, LIMIT, async (t) => {
    const { isPortFree } = await load();
    const server = createServer();
    const listening = await new Promise((resolve) => {
      server.once("error", () => resolve(false));
      server.listen(0, host, () => resolve(true));
    });
    if (!listening) return t.skip(`cannot listen on ${host}`);
    const { port } = server.address();

    try {
      assert.equal(await isPortFree(port), false);
    } finally {
      await new Promise((resolve) => server.close(resolve));
    }
    assert.equal(await isPortFree(port), true);
  });
}
