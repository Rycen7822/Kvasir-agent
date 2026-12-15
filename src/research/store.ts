import { randomUUID } from "node:crypto";
import { lstat, mkdir, open, readFile, realpath, rename, unlink, writeFile } from "node:fs/promises";
import { dirname, join, relative, resolve, sep } from "node:path";

export type CycleStatus = "active" | "paused" | "stopped" | "completed" | "limited" | "interrupted";
export type CycleIntent = "explore_new" | "refine_incumbent" | "discriminate" | "verify_robustness" | "surgical_repair" | "explain_fixed";
export interface CycleIncumbent {
  round: number;
  summary: string;
  metric?: string;
  runId?: string;
  candidatePath?: string;
  gitRef?: string;
}
export interface CycleLedgerEntry {
  round: number;
  direction?: string;
  intent?: string;
  outcome: string;
  summary: string;
  metric?: string;
  incumbent?: boolean;
  gitRef?: string;
  artifact?: string;
  result: string;
}
export interface CycleState {
  version: 1; id: string; project: string; goal: string; status: CycleStatus;
  phase: "preparing" | "deciding" | "executing" | "ready";
  round: number; maxRounds: number; deadline: number; maxLaunches: number; launches: number;
  requests: Array<{ key: string; runId?: string }>;
  previousTools: string[]; pauseRequested: boolean; sessionFile?: string;
  observation?: string; result?: string; error?: string;
  incumbent?: CycleIncumbent;
  ledger?: CycleLedgerEntry[];
}

export function stagnationNotice(ledger: CycleLedgerEntry[] | undefined): string {
  if (!ledger || ledger.length < 2) return "";
  const lastDir = ledger.at(-1)?.direction?.trim();
  if (!lastDir) return "";
  let streak = 0;
  for (let i = ledger.length - 1; i >= 0; i--) {
    const entry = ledger[i];
    if (entry.direction?.trim() !== lastDir || entry.incumbent) break;
    streak++;
  }
  return streak >= 2
    ? `Stagnation notice: ${streak} consecutive rounds stayed in direction "${lastDir}" without updating the incumbent; prefer a discriminating experiment, structural pivot, or calibrated stopping.`
    : "";
}

function cell(value: string | undefined, max = 90): string {
  return (value || "-").replace(/[\r\n|]+/g, " ").trim().slice(0, max) || "-";
}

export function renderLedger(state: CycleState): string {
  const lines = ["# Research Cycle Ledger", ""];
  if (state.incumbent) {
    const inc = state.incumbent;
    const details = [
      `round ${inc.round}`,
      inc.metric ? `metric=${inc.metric}` : "",
      inc.runId ? `run=${inc.runId}` : "",
      inc.gitRef ? `git=${inc.gitRef}` : "",
      inc.candidatePath ? `path=${inc.candidatePath}` : "",
    ].filter(Boolean).join(", ");
    lines.push(`- **Current incumbent**: ${inc.summary} (${details})`);
  } else {
    lines.push("- **Current incumbent**: none recorded");
  }
  const warning = stagnationNotice(state.ledger);
  if (warning) lines.push(`- **Warning**: ${warning}`);
  const entries = state.ledger || [];
  if (!entries.length) {
    lines.push("", "No completed rounds yet.");
    return lines.join("\n") + "\n";
  }
  lines.push(
    "",
    "| Round | Direction | Intent | Outcome | Metric | Incumbent | Git | Summary |",
    "| --- | --- | --- | --- | --- | --- | --- | --- |",
    ...entries.map(e =>
      `| ${e.round} | ${cell(e.direction, 32)} | ${cell(e.intent, 24)} | ${cell(e.outcome, 20)} | ${cell(e.metric, 32)} | ${e.incumbent ? "yes" : "-"} | ${cell(e.gitRef, 12)} | ${cell(e.summary, 100)} |`
    ),
  );
  return lines.join("\n") + "\n";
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
      ledger: [],
    });
    await store.acquire();
    try { await store.file("task.md", goal); await store.file("ledger.md", renderLedger(store.state)); await store.save(); }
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
        !Array.isArray(state.previousTools) || state.previousTools.some(tool => typeof tool !== "string") ||
        (state.ledger !== undefined && !Array.isArray(state.ledger)) ||
        (state.incumbent !== undefined && (!state.incumbent || typeof state.incumbent.summary !== "string"))) {
      throw new Error("Invalid research state");
    }
    if (!state.ledger) state.ledger = [];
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

  saveLedger() { return this.file("ledger.md", renderLedger(this.state)); }
  exhausted() { return this.state.round >= this.state.maxRounds || Date.now() >= this.state.deadline; }
  roundPath(file: string) { return `rounds/${String(this.state.round).padStart(4, "0")}/${file}`; }
}
