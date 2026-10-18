import { randomUUID } from "node:crypto";
import { lstat, mkdir, open, readFile, realpath, rename, unlink, writeFile } from "node:fs/promises";
import { dirname, join, relative, resolve, sep } from "node:path";

export type CycleStatus = "active" | "paused" | "stopped" | "completed" | "limited" | "interrupted";
export interface CycleState {
  version: 1; id: string; project: string; goal: string; status: CycleStatus;
  phase: "preparing" | "deciding" | "executing" | "ready";
  round: number; maxRounds: number; deadline: number; maxLaunches: number; launches: number;
  requests: Array<{ key: string; runId?: string }>;
  previousTools: string[]; pauseRequested: boolean; sessionFile?: string;
  observation?: string; result?: string; error?: string;
}

export async function safePath(root: string, path: string): Promise<string> {
  const target = resolve(root, path);
  const rel = relative(root, target);
  if (rel === ".." || rel.startsWith(`..${sep}`) || resolve(root) === target) throw new Error("Invalid research path");
  let cursor = target;
  while (true) {
    try { if ((await lstat(cursor)).isSymbolicLink()) throw new Error("Research paths cannot be symlinks"); }
    catch (error) { if ((error as NodeJS.ErrnoException).code !== "ENOENT") throw error; }
    if (cursor === root) break;
    const parent = dirname(cursor);
    if (parent === cursor) throw new Error("Research path escapes root");
    cursor = parent;
  }
  return target;
}

export class CycleStore {
  private writing: Promise<unknown> = Promise.resolve();
  private locked = false;
  readonly directory: string;
  readonly state: CycleState;
  constructor(directory: string, state: CycleState) { this.directory = directory; this.state = state; }

  static async create(project: string, goal: string, limits: { rounds: number; minutes: number; launches: number }, tools: string[]) {
    const canonical = await realpath(project);
    const id = `c_${randomUUID().replaceAll("-", "").slice(0, 16)}`;
    const directory = await safePath(canonical, `Kvasir-agent/research/cycles/${id}`);
    await mkdir(directory, { recursive: true });
    const store = new CycleStore(directory, {
      version: 1, id, project: canonical, goal, status: "active", phase: "preparing", round: 0,
      maxRounds: limits.rounds, deadline: Date.now() + limits.minutes * 60_000,
      maxLaunches: limits.launches, launches: 0, requests: [], previousTools: tools, pauseRequested: false,
    });
    await store.acquire();
    try { await store.file("task.md", goal); await store.save(); }
    catch (error) { await store.release(); throw error; }
    return store;
  }

  static async load(project: string, id: string) {
    if (!/^c_[a-f0-9]{16}$/.test(id)) throw new Error("Invalid research cycle ID");
    const canonical = await realpath(project);
    const directory = await safePath(canonical, `Kvasir-agent/research/cycles/${id}`);
    const path = await safePath(directory, "state.json");
    const state = JSON.parse(await readFile(path, "utf8")) as CycleState;
    if (state.version !== 1 || state.id !== id || state.project !== canonical ||
        typeof state.goal !== "string" || !["active", "paused", "stopped", "completed", "limited", "interrupted"].includes(state.status) ||
        !["preparing", "deciding", "executing", "ready"].includes(state.phase) ||
        !Number.isInteger(state.round) || state.round < 0 || !Number.isFinite(state.deadline) ||
        !Number.isInteger(state.maxRounds) || state.maxRounds <= 0 ||
        !Number.isInteger(state.maxLaunches) || state.maxLaunches <= 0 ||
        !Number.isInteger(state.launches) || state.launches < 0 ||
        !Array.isArray(state.requests) || state.requests.some(request => !request || typeof request.key !== "string" ||
          !request.key.startsWith(`${id}-`) || (request.runId !== undefined && typeof request.runId !== "string")) ||
        !Array.isArray(state.previousTools) || state.previousTools.some(tool => typeof tool !== "string")) {
      throw new Error("Invalid research state");
    }
    if (state.result) await safePath(directory, state.result);
    return new CycleStore(directory, state);
  }

  async acquire(): Promise<void> {
    const path = join(this.directory, "writer.lock");
    try {
      const file = await open(path, "wx");
      try { await file.writeFile(JSON.stringify({ pid: process.pid })); this.locked = true; }
      finally { await file.close(); }
    } catch (error) {
      if ((error as NodeJS.ErrnoException).code !== "EEXIST") throw error;
      const owner = JSON.parse(await readFile(path, "utf8"));
      if (!Number.isInteger(owner.pid) || owner.pid <= 0) throw new Error("Invalid research writer lock");
      try { process.kill(owner.pid, 0); }
      catch (probe) {
        if ((probe as NodeJS.ErrnoException).code === "ESRCH") { await unlink(path); return this.acquire(); }
        throw probe;
      }
      throw new Error(`Research cycle is already owned by process ${owner.pid}`);
    }
  }

  async release() {
    try { await this.writing; }
    finally { if (this.locked) { await unlink(join(this.directory, "writer.lock")); this.locked = false; } }
  }

  async file(name: string, content: string) {
    const path = await safePath(this.directory, name);
    await mkdir(dirname(path), { recursive: true });
    const temporary = `${path}.${randomUUID()}.tmp`;
    try { await writeFile(temporary, content, { flag: "wx" }); await rename(temporary, path); }
    finally { await unlink(temporary).catch(error => { if (error.code !== "ENOENT") throw error; }); }
    return path;
  }

  save() {
    const snapshot = JSON.stringify(this.state, null, 2) + "\n";
    this.writing = this.writing.catch(() => {}).then(() => this.file("state.json", snapshot));
    return this.writing;
  }

  exhausted() { return this.state.round >= this.state.maxRounds || Date.now() >= this.state.deadline; }
  roundPath(file: string) { return `rounds/${String(this.state.round).padStart(4, "0")}/${file}`; }
}
