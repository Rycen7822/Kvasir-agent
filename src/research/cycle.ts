import { execFile, spawn, type ChildProcess } from "node:child_process";
import { createHash } from "node:crypto";
import { access, chmod, copyFile, lstat, mkdir, open, readdir, readFile, readlink, realpath, rm, stat } from "node:fs/promises";
import { dirname, isAbsolute, join, relative, resolve, sep } from "node:path";
import { promisify } from "node:util";
import type { ExtensionAPI, ExtensionCommandContext, ExtensionContext, TurnEndEvent, BoundaryResult } from "@earendil-works/pi-coding-agent";
import { Backend, PACKAGE_ROOT, type Payload, type RunTracker } from "../backend.ts";
import {
  CycleStore,
  contractLimits,
  isValidRunId,
  metaReviewNotice,
  recallNegativeResults,
  recomputeDirectionCounts,
  renderContractLines,
  renderLedger,
  renderTask,
  safePath,
  validateDirectionGate,
  type CycleContract,
  type CycleDecision,
  type CycleDiagnosticLead,
  type CycleIncumbent,
  type CycleScopeStatus,
} from "./store.ts";
import type { Worker } from "./worker.ts";

const execFileAsync = promisify(execFile);
const MARKER = "kvasir-research-start";
const TERMINAL = new Set(["completed", "failed", "timed_out", "cancelled", "interrupted", "imported"]);
export interface Limits { rounds: number; minutes: number; launches: number }
export interface DecisionOptions {
  direction?: string;
  intent?: string;
  decision?: CycleDecision;
  scopeStatus?: CycleScopeStatus;
  prevOutcome?: string;
  incumbent?: Omit<CycleIncumbent, "round">;
  screeningLead?: Omit<CycleIncumbent, "round">;
  diagnosticLead?: Omit<CycleDiagnosticLead, "round">;
  cleanReset?: boolean;
  stretchTarget?: string;
}

const CLEAN_RESET_EXCLUDES = new Set([
  ".git",
  "Kvasir-agent",
  ".kvasir",
  ".work",
  ".claude",
  ".agents",
  ".nanocode",
  ".nanoclimb",
  ".nanoclimb_drain",
  ".nc-climb",
  ".nc-research",
  "nohup.out",
  "runner.exit",
  "results.tsv",
  "node_modules",
  ".venv",
  "__pycache__",
]);
const SAFE_GIT_REF = /^[A-Za-z0-9._/~^-]{1,64}$/;

function isSafeGitRef(ref: string): boolean {
  return SAFE_GIT_REF.test(ref) && !ref.startsWith("-");
}

function normalizeRecordGitRef(label: string, raw: unknown): string | undefined {
  if (raw === undefined) return undefined;
  if (typeof raw !== "string") throw new Error(`Invalid ${label} gitRef: ${String(raw)}`);
  const trimmed = raw.trim();
  if (!isSafeGitRef(trimmed)) throw new Error(`Invalid ${label} gitRef: ${trimmed || raw}`);
  return trimmed;
}

function hasExcludedPart(relPath: string): boolean {
  return Boolean(relPath) && relPath.split(sep).some(part => CLEAN_RESET_EXCLUDES.has(part));
}

function mergeRunIds(...lists: Array<ReadonlyArray<string | undefined> | undefined>): string[] {
  const out: string[] = [];
  const seen = new Set<string>();
  for (const list of lists) {
    if (!list) continue;
    for (const raw of list) {
      if (typeof raw !== "string") continue;
      const id = raw.trim();
      if (id && isValidRunId(id) && !seen.has(id)) {
        seen.add(id);
        out.push(id);
      }
    }
  }
  return out;
}

function isSupportingReceipt(receipt: Payload): boolean {
  if (typeof receipt.run_id !== "string" || !receipt.run_id.trim()) return false;
  const status = typeof receipt.status === "string" ? receipt.status : "";
  if (status !== "completed" && status !== "imported") return false;
  if (receipt.evidence_status !== undefined && receipt.evidence_status !== "recorded" && receipt.evidence_status !== "verified") {
    return false;
  }
  if (receipt.exit_code !== undefined && receipt.exit_code !== 0) return false;
  return true;
}

export async function gitArchiveToDir(
  project: string,
  resolvedRef: string,
  targetDir: string,
  timeoutMs = 60_000,
  killGraceMs = 2_000,
): Promise<boolean> {
  if (!isSafeGitRef(resolvedRef)) return false;
  await mkdir(targetDir, { recursive: true });
  return new Promise<boolean>(resolvePromise => {
    const git = spawn("git", ["archive", "--format=tar", resolvedRef], {
      cwd: project,
      stdio: ["ignore", "pipe", "ignore"],
    });
    const tar = spawn("tar", ["-xf", "-", "-C", targetDir], {
      stdio: ["pipe", "ignore", "ignore"],
    });
    let settled = false;
    let failed = false;
    let gitDone = false;
    let tarDone = false;
    let gitCode: number | null = null;
    let tarCode: number | null = null;
    let killTimer: ReturnType<typeof setTimeout> | undefined;
    let hardTimer: ReturnType<typeof setTimeout> | undefined;
    const finish = (ok: boolean) => {
      if (settled) return;
      settled = true;
      clearTimeout(timer);
      if (killTimer) clearTimeout(killTimer);
      if (hardTimer) clearTimeout(hardTimer);
      resolvePromise(ok);
    };
    const safeKill = (proc: ChildProcess, sig: NodeJS.Signals) => {
      try { if (proc.exitCode === null && proc.signalCode === null) proc.kill(sig); } catch {}
    };
    const maybeDone = () => {
      if (gitDone && tarDone) finish(!failed && gitCode === 0 && tarCode === 0);
    };
    const abortAndWait = () => {
      if (failed) return;
      failed = true;
      try { git.stdout.unpipe(tar.stdin); } catch {}
      try { tar.stdin.destroy(); } catch {}
      if (!gitDone) safeKill(git, "SIGTERM");
      if (!tarDone) safeKill(tar, "SIGTERM");
      maybeDone();
      if (!settled) {
        killTimer = setTimeout(() => {
          if (!gitDone) safeKill(git, "SIGKILL");
          if (!tarDone) safeKill(tar, "SIGKILL");
          hardTimer = setTimeout(() => finish(false), Math.max(100, killGraceMs));
          hardTimer.unref();
        }, Math.max(10, killGraceMs));
        killTimer.unref();
      }
    };
    const timer = setTimeout(abortAndWait, timeoutMs);
    timer.unref();
    git.on("error", () => { gitDone = true; gitCode = 1; abortAndWait(); });
    tar.on("error", () => { tarDone = true; tarCode = 1; abortAndWait(); });
    git.stdout.on("error", () => {});
    tar.stdin.on("error", () => {});
    git.stdout.pipe(tar.stdin);
    git.on("close", (code, sig) => {
      gitDone = true;
      gitCode = sig ? 1 : (code ?? 1);
      if (gitCode !== 0 && !tarDone) {
        try { tar.stdin.end(); } catch {}
      }
      maybeDone();
    });
    tar.on("close", (code, sig) => {
      tarDone = true;
      tarCode = sig ? 1 : (code ?? 1);
      if (tarCode !== 0 && !gitDone) abortAndWait();
      maybeDone();
    });
  });
}

async function makeDirsWritable(rootPath: string): Promise<void> {
  const st = await lstat(rootPath).catch(() => null);
  if (!st || st.isSymbolicLink() || !st.isDirectory()) return;
  if ((st.mode & 0o700) !== 0o700) {
    await chmod(rootPath, (st.mode & 0o777) | 0o700).catch(() => {});
  }
  const entries = await readdir(rootPath, { withFileTypes: true }).catch(() => []);
  for (const entry of entries) {
    if (entry.isDirectory() && !entry.isSymbolicLink()) {
      await makeDirsWritable(join(rootPath, entry.name));
    }
  }
}

async function forceRm(targetPath: string): Promise<void> {
  await makeDirsWritable(targetPath);
  await rm(targetPath, { recursive: true, force: true });
}

export async function sanitizeExtractedTree(rootDir: string): Promise<void> {
  const canonicalRoot = await realpath(rootDir);
  const insideRoot = (candidate: string) => candidate === canonicalRoot || candidate.startsWith(canonicalRoot + sep);
  async function walk(dir: string): Promise<void> {
    const dirStat = await lstat(dir).catch(() => null);
    if (dirStat && !dirStat.isSymbolicLink() && dirStat.isDirectory() && (dirStat.mode & 0o700) !== 0o700) {
      await chmod(dir, (dirStat.mode & 0o777) | 0o700);
    }
    const entries = await readdir(dir, { withFileTypes: true });
    for (const entry of entries) {
      const full = join(dir, entry.name);
      if (CLEAN_RESET_EXCLUDES.has(entry.name)) {
        await forceRm(full);
      } else if (entry.isSymbolicLink()) {
        const rawTarget = await readlink(full).catch(() => "");
        const badRaw = !rawTarget || isAbsolute(rawTarget) || rawTarget.includes("\0") || rawTarget.includes("\\");
        const lexical = badRaw ? "" : resolve(dirname(full), rawTarget);
        const lexOk = !badRaw && insideRoot(lexical) && !hasExcludedPart(relative(canonicalRoot, lexical));
        const real = lexOk ? await realpath(full).catch(() => null) : null;
        const realOk = Boolean(real && insideRoot(real) && !hasExcludedPart(relative(canonicalRoot, real)));
        if (!realOk) await rm(full, { force: true });
      } else if (entry.isDirectory()) {
        await walk(full);
      }
    }
  }
  await walk(canonicalRoot);
}

async function copyCleanTree(srcRoot: string, dstRoot: string, maxDepth = 64, maxEntries = 200_000): Promise<void> {
  const canonicalRoot = await realpath(srcRoot);
  const visited = new Set<string>([canonicalRoot]);
  let count = 0;
  async function walk(curSrc: string, curDst: string, depth: number): Promise<void> {
    if (depth > maxDepth) return;
    const entries = await readdir(curSrc, { withFileTypes: true });
    for (const entry of entries) {
      if (CLEAN_RESET_EXCLUDES.has(entry.name)) continue;
      if (++count > maxEntries) throw new Error("Clean-reset workspace exceeds entry limit");
      const srcPath = join(curSrc, entry.name);
      const dstPath = join(curDst, entry.name);
      if (entry.isSymbolicLink()) {
        const real = await realpath(srcPath).catch(() => null);
        if (!real) continue;
        if (real !== canonicalRoot && !real.startsWith(canonicalRoot + sep)) continue;
        if (hasExcludedPart(relative(canonicalRoot, real))) continue;
        const st = await stat(real).catch(() => null);
        if (!st) continue;
        if (st.isFile()) {
          await copyFile(real, dstPath);
        } else if (st.isDirectory()) {
          if (visited.has(real)) continue;
          visited.add(real);
          await mkdir(dstPath, { recursive: true });
          await walk(real, dstPath, depth + 1);
          visited.delete(real);
        }
      } else if (entry.isDirectory()) {
        const real = await realpath(srcPath).catch(() => null);
        if (!real || visited.has(real)) continue;
        visited.add(real);
        await mkdir(dstPath, { recursive: true });
        await walk(real, dstPath, depth + 1);
        visited.delete(real);
      } else if (entry.isFile()) {
        await copyFile(srcPath, dstPath);
      }
    }
  }
  await mkdir(dstRoot, { recursive: true });
  await walk(canonicalRoot, dstRoot, 0);
}

export async function stageCleanResetWorkspace(
  project: string,
  targetDir: string,
  incumbent?: CycleIncumbent,
): Promise<{ method: "git_archive" | "clean_copy"; resolvedRef?: string }> {
  const canonicalProject = await realpath(project);
  if (resolve(targetDir) === canonicalProject) {
    throw new Error("Clean-reset target directory cannot equal project root");
  }
  const requestedRef = incumbent?.gitRef?.trim();
  if (requestedRef && !isSafeGitRef(requestedRef)) {
    throw new Error(`Invalid incumbent gitRef for clean reset: ${requestedRef}`);
  }
  await forceRm(targetDir);
  await mkdir(targetDir, { recursive: true });

  let method: "git_archive" | "clean_copy" = "clean_copy";
  let resolvedRef: string | undefined;
  const candidateRef = requestedRef || "HEAD";
  const resolvedSha =
    (await gitRead(canonicalProject, ["rev-parse", "--verify", "--quiet", `${candidateRef}^{commit}`])) ||
    (await gitRead(canonicalProject, ["rev-parse", "--verify", "--quiet", `${candidateRef}^{tree}`]));
  if (resolvedSha && /^[0-9a-f]{40}$/i.test(resolvedSha)) {
    const ok = await gitArchiveToDir(canonicalProject, resolvedSha, targetDir);
    if (ok) {
      await sanitizeExtractedTree(targetDir);
      method = "git_archive";
      resolvedRef = resolvedSha;
    } else {
      await forceRm(targetDir);
      await mkdir(targetDir, { recursive: true });
    }
  }
  if (method !== "git_archive") {
    await copyCleanTree(canonicalProject, targetDir);
  }
  if (incumbent?.candidatePath) {
    try {
      const srcCandidate = await safePath(canonicalProject, incumbent.candidatePath);
      const st = await lstat(srcCandidate);
      if (st.isFile()) {
        const rel = relative(canonicalProject, srcCandidate);
        if (!rel.split(sep).some(part => CLEAN_RESET_EXCLUDES.has(part))) {
          const canonicalTarget = await realpath(targetDir);
          const dstCandidate = await safePath(canonicalTarget, rel);
          await mkdir(dirname(dstCandidate), { recursive: true });
          await rm(dstCandidate, { force: true });
          await copyFile(srcCandidate, dstCandidate);
        }
      }
    } catch {}
  }
  return { method, resolvedRef };
}

async function gitRead(project: string, args: string[]): Promise<string | undefined> {
  try {
    const { stdout } = await execFileAsync("git", args, { cwd: project, timeout: 3000, maxBuffer: 64 * 1024 });
    return stdout.trim();
  } catch {
    return undefined;
  }
}

async function gitHead(project: string): Promise<string | undefined> {
  return gitRead(project, ["rev-parse", "--short", "HEAD"]);
}

async function gitSnapshot(project: string): Promise<{ ref?: string; summary: string }> {
  const ref = await gitHead(project);
  if (!ref) return { summary: "Not a git repository (or no commits yet)." };
  const [status, diffStat] = await Promise.all([
    gitRead(project, ["status", "--short"]),
    gitRead(project, ["diff", "--stat"]),
  ]);
  const parts = [`HEAD: ${ref}`, status ? `Status:\n${status.slice(0, 800)}` : "Working tree clean."];
  if (diffStat) parts.push(`Diff stat:\n${diffStat.slice(0, 800)}`);
  return { ref, summary: parts.join("\n") };
}

function parseSelectedEvidenceSpecs(assessment: string): Array<{ relPath: string; start?: number; end?: number }> {
  const header = /^##\s+Selected Evidence\b[^\n]*\n([\s\S]*)/mi.exec(assessment);
  if (!header) return [];
  const nextHeading = /^##\s/m.exec(header[1]);
  const block = nextHeading ? header[1].slice(0, nextHeading.index) : header[1];
  const specs: Array<{ relPath: string; start?: number; end?: number }> = [];
  const seen = new Set<string>();
  for (const rawLine of block.split("\n")) {
    const line = rawLine.replace(/^\s*(?:[-*]|\d+\.)\s+/, "").trim();
    if (!line) continue;
    const token = line.startsWith("`") ? line.slice(1).split("`", 1)[0] : line.split(/[\s—–|()]/, 1)[0];
    const match = /^([^:\s][^:]*?)(?::(\d+)(?:-(\d+))?)?$/.exec(token.replace(/[.,;]+$/, ""));
    if (!match) continue;
    const relPath = match[1].replace(/^\.\//, "");
    const key = `${relPath}:${match[2] || ""}-${match[3] || ""}`;
    if (!relPath || seen.has(key)) continue;
    seen.add(key);
    specs.push({ relPath, start: match[2] ? Number(match[2]) : undefined, end: match[3] ? Number(match[3]) : match[2] ? Number(match[2]) : undefined });
    if (specs.length >= 8) break;
  }
  return specs;
}

const SELECTED_EVIDENCE_MAX_BYTES = 256 * 1024;

async function readBoundedTextFile(target: string, maxBytes = SELECTED_EVIDENCE_MAX_BYTES): Promise<string | null> {
  const pre = await lstat(target);
  if (!pre.isFile()) return null;
  const fh = await open(target, "r");
  try {
    const st = await fh.stat();
    if (!st.isFile()) return null;
    const cap = Math.min(Math.max(st.size, 0), maxBytes);
    const buf = Buffer.allocUnsafe(cap);
    let offset = 0;
    while (offset < cap) {
      const { bytesRead } = await fh.read(buf, offset, cap - offset, offset);
      if (bytesRead <= 0) break;
      offset += bytesRead;
    }
    const slice = buf.subarray(0, offset);
    if (slice.includes(0)) return null;
    return slice.toString("utf8");
  } finally {
    await fh.close();
  }
}

async function loadSelectedEvidence(project: string, assessment: string, fallbackEvidence: string): Promise<string> {
  const specs = parseSelectedEvidenceSpecs(assessment);
  if (!specs.length) return fallbackEvidence;
  const canonical = await realpath(project);
  let curated = "";
  for (const spec of specs) {
    if (curated.length >= 16_000) break;
    if (spec.relPath.toLowerCase().endsWith(".pdf")) continue;
    try {
      const target = await safePath(canonical, spec.relPath);
      const text = await readBoundedTextFile(target);
      if (text === null) continue;
      let excerpt = text;
      let label = spec.relPath;
      if (spec.start !== undefined) {
        const lines = text.split("\n");
        const from = Math.max(1, spec.start);
        if (from > lines.length) continue;
        const to = Math.min(lines.length, Math.max(from, spec.end ?? from));
        excerpt = lines.slice(from - 1, to).join("\n");
        label = `${spec.relPath}:${from}-${to}`;
      }
      const budget = Math.min(4000, 16_000 - curated.length);
      curated += `\n### Selected evidence ${label}\n${excerpt.slice(0, budget)}\n`;
    } catch {
      continue;
    }
  }
  return curated || fallbackEvidence;
}

function summarizeHandover(text: string): string {
  const cleaned = text.split("\n").map(line => line.replace(/^#+\s*/, "").trim()).find(line => line.length > 0) || "Completed round";
  return cleaned.slice(0, 140);
}

export class ResearchCycle {
  store?: CycleStore;
  private cancellation = new AbortController();
  private bootstrap = false;
  private observation = "";
  private busy = false;
  private preparing?: Promise<void>;
  private deadlineTimer?: ReturnType<typeof setTimeout>;
  private investigation?: Promise<void>;
  private closing?: Promise<void>;
  private lockHolders = 0;

  private pi: ExtensionAPI;
  private backend: Backend;
  private worker: Worker;
  constructor(pi: ExtensionAPI, backend: Backend, worker: Worker) { this.pi = pi; this.backend = backend; this.worker = worker; }
  get active() { return this.store?.state.status === "active"; }

  private canRelease(store = this.store): boolean {
    return Boolean(
      store &&
      store === this.store &&
      store.isLocked &&
      !this.active &&
      !this.busy &&
      !this.investigation &&
      !this.preparing &&
      !this.closing &&
      this.lockHolders === 0,
    );
  }
  private async releaseIfIdle(store = this.store) {
    if (this.canRelease(store)) await store!.release();
  }
  private activate() {
    if (!this.active) { this.restore(); return; }
    this.pi.setActiveTools(["ka_research_step", ...this.pi.getAllTools().filter(tool => tool.name === "read").map(tool => tool.name)]);
  }
  private restore() {
    if (this.store) this.pi.setActiveTools(this.store.state.previousTools);
    if (!this.active) { clearTimeout(this.deadlineTimer); this.deadlineTimer = undefined; }
  }
  private armDeadline(ctx: ExtensionContext) {
    clearTimeout(this.deadlineTimer);
    const remaining = this.store!.state.deadline - Date.now();
    this.deadlineTimer = setTimeout(() => {
      if (!this.active) return;
      if (Date.now() < this.store!.state.deadline) { this.armDeadline(ctx); return; }
      const store = this.store!;
      this.cancellation.abort(); ctx.abort?.();
      this.closing = this.limit(false).then(() => this.stopRuns(store)).catch(async error => {
        store.state.error = `Time limit reached; cleanup requires attention: ${String(error)}`;
        await store.save().catch(() => {});
      }).finally(async () => {
        this.closing = undefined;
        await this.releaseIfIdle(store);
      });
    }, Math.max(1, Math.min(remaining, 2_147_483_647)));
    this.deadlineTimer.unref();
  }
  private marker() { return { customType: MARKER, content: "Continue the bounded Kvasir research cycle.", display: false }; }
  private signal(ctx: ExtensionContext) {
    return ctx.signal ? AbortSignal.any([ctx.signal, this.cancellation.signal]) : this.cancellation.signal;
  }

  async start(ctx: ExtensionCommandContext, goal: string, limits: Limits, contract?: CycleContract) {
    if (this.active || this.busy || this.preparing || this.closing) throw new Error("Pause or stop the current research cycle and let cleanup finish first");
    if (!goal.trim()) throw new Error("Provide a research goal");
    for (const value of Object.values(limits)) if (!Number.isSafeInteger(value) || value <= 0) throw new Error("Research limits must be positive integers");
    const ready = await this.backend.call("ka_research_status", { project: ctx.cwd });
    if (!ready.ok) throw new Error("Initialize this project manually before starting a research cycle");
    await this.store?.release();
    const store = await CycleStore.create(ctx.cwd, goal, limits, this.pi.getActiveTools(), contract);
    this.store = store;
    this.lockHolders++;
    try {
      store.state.sessionFile = ctx.sessionManager.getSessionFile();
      this.cancellation = new AbortController(); this.armDeadline(ctx); this.activate();
      await this.prepare(ctx);
      if (this.active) { this.bootstrap = true; this.pi.sendMessage(this.marker(), { triggerTurn: true }); }
      else { await this.closing; this.restore(); }
      return this.status();
    } finally {
      this.lockHolders--;
      await this.releaseIfIdle(store);
    }
  }

  async resume(ctx: ExtensionCommandContext, id: string) {
    if (this.active || this.busy || this.preparing || this.closing) throw new Error("A research cycle or its cleanup is already active");
    const ready = await this.backend.call("ka_research_status", { project: ctx.cwd });
    if (!ready.ok) throw new Error("Initialize this project manually before resuming research");
    await this.store?.release();
    const store = await CycleStore.load(ctx.cwd, id);
    if (["completed", "stopped", "limited"].includes(store.state.status)) throw new Error("This research cycle has ended; start a new bounded cycle");
    await store.acquire(); this.store = store;
    this.lockHolders++;
    try {
      store.state.previousTools = this.pi.getActiveTools();
      if (store.exhausted()) {
        await this.limit();
        return this.status();
      }
      store.state.status = "active"; store.state.pauseRequested = false;
      this.cancellation = new AbortController();
      this.armDeadline(ctx);
      try {
        const receipts = await this.receipts();
        if (this.active) await store.file("recovery.md", JSON.stringify(receipts, null, 2));
      } catch (error) { await this.interrupt(error); throw error; }
      if (!this.active) {
        await this.closing;
        this.restore();
        return this.status();
      }
      if (store.exhausted()) {
        await this.limit();
        return this.status();
      }
      if (store.state.phase === "executing") {
        store.state.error = "Prior executor interrupted; inspect saved handover/session and existing runs before another investigation.";
        store.state.phase = "ready";
      }
      await store.save();
      if (!this.active) {
        await this.closing;
        this.restore();
        return this.status();
      }
      this.activate(); await this.prepare(ctx);
      if (this.active) { this.bootstrap = true; this.pi.sendMessage(this.marker(), { triggerTurn: true }); }
      else { await this.closing; this.restore(); }
      return this.status();
    } finally {
      this.lockHolders--;
      await this.releaseIfIdle(store);
    }
  }

  status() {
    const store = this.store;
    return store ? {
      ...store.state,
      directory: store.directory,
      remaining_ms: Math.max(0, store.state.deadline - Date.now()),
      meta_review_notice: metaReviewNotice(store.state) || undefined,
    } : { status: "idle" };
  }

  async pause() {
    if (!this.store || !this.active) return this.status();
    const store = this.store;
    this.lockHolders++;
    try {
      store.state.pauseRequested = true;
      if (!this.busy && store.state.phase !== "executing") {
        store.state.status = "paused"; this.cancellation.abort(); this.restore();
        await this.preparing?.catch(() => {});
      }
      await store.save();
      return this.status();
    } finally {
      this.lockHolders--;
      await this.releaseIfIdle(store);
    }
  }

  async stop() {
    if (!this.store) return this.status();
    const store = this.store;
    this.lockHolders++;
    try {
      await this.closing;
      if (["completed", "limited", "stopped"].includes(store.state.status)) {
        if (store.state.requests.length) {
          if (!store.isLocked) await store.acquire();
          await this.stopRuns(store);
        }
        return this.status();
      }
      if (!store.isLocked) {
        await store.acquire();
        const latest = await CycleStore.load(store.state.project, store.state.id);
        const prevTools = store.state.previousTools;
        const target = store.state as unknown as Record<string, unknown>;
        for (const key of Object.keys(target)) delete target[key];
        Object.assign(store.state, latest.state, { previousTools: prevTools });
        if (["completed", "limited", "stopped"].includes(store.state.status)) {
          if (store.state.requests.length) await this.stopRuns(store);
          return this.status();
        }
      }
      store.state.status = "stopped"; this.cancellation.abort();
      await this.preparing?.catch(() => {});
      await store.save(); await this.stopRuns(store);
      return this.status();
    } finally {
      this.lockHolders--;
      this.restore();
      await this.releaseIfIdle(store);
    }
  }

  async shutdown() {
    if (!this.store) return;
    const store = this.store;
    this.lockHolders++;
    try {
      this.cancellation.abort();
      const ownsCycle = this.active || this.busy || Boolean(this.investigation || this.preparing || this.closing) || store.isLocked;
      if (!ownsCycle) return;
      if (this.active) {
        store.state.status = "interrupted"; await store.save();
      }
      await this.investigation;
      await this.preparing?.catch(() => {});
      await this.closing;
      if (store.isLocked) await this.stopRuns(store);
    } finally {
      this.lockHolders--;
      this.restore();
      await this.releaseIfIdle(store);
    }
  }

  async detach() {
    await this.shutdown();
    this.store = undefined; this.bootstrap = false; this.observation = "";
  }

  private async interrupt(error: unknown) {
    if (!this.store) return;
    const store = this.store;
    if (this.active) store.state.status = "interrupted";
    store.state.error = String(error).slice(0, 2000);
    this.cancellation.abort();
    try { await store.save(); } finally { this.restore(); await this.releaseIfIdle(store); }
  }

  async input(event: { source: string; text: string }) {
    if (!this.active || event.source === "extension") return;
    try {
      this.store!.state.goal += `\n\n## User update\n${event.text}`;
      await this.store!.file("task.md", renderTask(this.store!.state.goal, this.store!.state.contract)); await this.store!.save();
    } catch (error) { await this.interrupt(error); throw error; }
  }

  async beforeStart(event: { messageType: string }, ctx: ExtensionContext) {
    if (!this.active || event.messageType !== "user") return;
    await this.prepare(ctx);
    if (this.active) { this.bootstrap = true; return { message: this.marker() }; }
  }

  context(messages: any[]) {
    if (!this.bootstrap || !this.observation) return;
    const marker = messages.findLastIndex(message => message.role === "custom" && message.customType === MARKER);
    if (marker < 0) throw new Error("Missing research context boundary");
    return { messages: [{ role: "user", content: [{ type: "text", text: this.observation }], timestamp: Date.now() }, ...messages.slice(marker + 1)] };
  }

  async boundary(event: TurnEndEvent, ctx: ExtensionContext): Promise<BoundaryResult | undefined> {
    if (!this.store) return;
    if (this.active && event.message.role === "assistant" && ["error", "aborted"].includes(event.message.stopReason)) {
      await this.interrupt(event.message.errorMessage || `Actor response ${event.message.stopReason}`);
    }
    if (this.active && this.store.state.phase === "ready") {
      await this.prepare(ctx);
      this.bootstrap = false;
      if (this.active) return { entries: [{ type: "compaction", summary: this.observation, firstKeptEntryId: null }], continue: true };
    }
    if (this.active && this.store.state.phase === "deciding" && event.message.role === "assistant" && !event.message.content.some(item => item.type === "toolCall")) {
      this.store.state.status = "paused";
      this.store.state.error = "Actor returned without an execute/finish decision; paused without retrying.";
      await this.store.save(); this.restore(); await this.releaseIfIdle(this.store);
    }
    if (this.bootstrap) {
      this.bootstrap = false;
      return { entries: [{ type: "compaction", summary: this.observation, firstKeptEntryId: event.messageEntryId }] };
    }
  }

  async decision(action: "execute" | "finish", text: string, ctx: ExtensionContext, signal?: AbortSignal, options?: DecisionOptions) {
    const store = this.store;
    if (!store || !this.active || store.state.phase !== "deciding" || this.busy) throw new Error("No research decision is currently open");
    if (!text.trim()) throw new Error("Provide a complete work order or final summary");
    let normalizedStretchTarget: string | undefined;
    if (options?.stretchTarget !== undefined) {
      if (typeof options.stretchTarget !== "string") throw new Error("stretch_target must be a string");
      const trimmed = options.stretchTarget.trim();
      if (!trimmed || trimmed.length > 160) throw new Error("stretch_target must be 1..160 non-whitespace characters");
      normalizedStretchTarget = trimmed;
    }
    const incumbentGitRef = normalizeRecordGitRef("incumbent", options?.incumbent?.gitRef);
    const screeningLeadGitRef = normalizeRecordGitRef("screeningLead", options?.screeningLead?.gitRef);
    const diagnosticLeadGitRef = normalizeRecordGitRef("diagnosticLead", options?.diagnosticLead?.gitRef);
    if (action === "execute" && options?.cleanReset) {
      const candidateGitRef = incumbentGitRef || store.state.incumbent?.gitRef?.trim();
      if (candidateGitRef && !isSafeGitRef(candidateGitRef)) {
        throw new Error(`Invalid incumbent gitRef for clean reset: ${candidateGitRef}`);
      }
    }
    for (const rid of [
      options?.incumbent?.runId,
      ...(options?.incumbent?.confirmationRunIds || []),
      options?.screeningLead?.runId,
      options?.diagnosticLead?.runId,
    ]) {
      if (rid !== undefined && !isValidRunId(rid)) {
        throw new Error(`Invalid run_id: ${rid}`);
      }
    }
    const prev = (store.state.ledger || []).find(entry => entry.round === store.state.round);
    const effectiveScope =
      options?.scopeStatus === "narrowed_diagnostic" || options?.scopeStatus === "secondary_only"
        ? options.scopeStatus
        : prev?.scopeStatus;
    validateDirectionGate(store.state, {
      direction: options?.direction,
      decision: action === "execute" ? options?.decision : undefined,
      scopeStatus: effectiveScope,
      incumbent: options?.incumbent,
    });
    if (options?.incumbent) {
      const checkIds = mergeRunIds([options.incumbent.runId], options.incumbent.confirmationRunIds);
      for (const rid of checkIds) {
        const recPath = await safePath(store.state.project, join("Kvasir-agent", "runs", rid, "run.json"));
        try {
          const rec = JSON.parse(await readFile(recPath, "utf8")) as { spec?: { result_origin?: { kind?: string } } };
          if (rec?.spec?.result_origin?.kind === "replayed") {
            throw new Error(`Replayed run ${rid} cannot promote incumbent directly; record as screening_lead and confirm on fresh runs.`);
          }
        } catch (err) {
          if (err instanceof Error && err.message.includes("cannot promote incumbent directly")) throw err;
        }
      }
    }
    if (action === "execute" && store.exhausted()) {
      await this.limit();
      throw new Error("Research budget exhausted");
    }
    const needGit = Boolean(
      (options?.incumbent && !incumbentGitRef) ||
      (!options?.incumbent && options?.screeningLead && !screeningLeadGitRef) ||
      (options?.diagnosticLead && !diagnosticLeadGitRef),
    );
    const defaultGitRef = needGit ? await gitHead(store.state.project) : undefined;
    let ledgerChanged = false;
    if (prev && options?.prevOutcome) {
      prev.outcome = options.prevOutcome;
      ledgerChanged = true;
    }
    if (options?.incumbent) {
      store.state.incumbent = {
        round: store.state.round,
        ...options.incumbent,
        gitRef: incumbentGitRef || defaultGitRef,
      };
      store.state.screeningLead = undefined;
      if (prev) {
        prev.incumbent = true;
        if (options.incumbent.metric) prev.metric = options.incumbent.metric;
        const mergedPrevRuns = mergeRunIds(prev.runIds, [options.incumbent.runId], options.incumbent.confirmationRunIds);
        if (mergedPrevRuns.length) prev.runIds = mergedPrevRuns;
      }
      ledgerChanged = true;
    } else if (options?.screeningLead) {
      store.state.screeningLead = {
        round: store.state.round,
        ...options.screeningLead,
        gitRef: screeningLeadGitRef || defaultGitRef,
      };
      ledgerChanged = true;
    }
    if (options?.diagnosticLead) {
      const lead: CycleDiagnosticLead = {
        round: store.state.round,
        ...options.diagnosticLead,
        gitRef: diagnosticLeadGitRef || defaultGitRef,
      };
      store.state.diagnosticLeads = [
        ...(store.state.diagnosticLeads || []).filter(item => item.round !== lead.round),
        lead,
      ];
      ledgerChanged = true;
    }
    if (ledgerChanged) await store.saveLedger();
    if (action === "finish") {
      this.busy = true;
      try {
        let receipts = store.state.requests.length ? await this.receipts() : [];
        const runningIds = new Set(
          receipts
            .filter(r => typeof r.run_id === "string" && !TERMINAL.has(r.status))
            .map(r => r.run_id as string),
        );
        if (runningIds.size) {
          for (const runId of runningIds) {
            const stopped = await this.backend.call("ka_experiment", { project: store.state.project, action: "stop", run_id: runId });
            if (!stopped.ok) throw new Error(stopped.error || "Cannot stop experiment");
          }
          receipts = await this.receipts();
        }
        const seenReceiptIds = new Set(mergeRunIds(receipts.map(r => (typeof r.run_id === "string" ? r.run_id : undefined))));
        const extraCandidateIds = mergeRunIds(
          ...(store.state.ledger || []).map(entry => entry.runIds),
          [store.state.incumbent?.runId],
          store.state.incumbent?.confirmationRunIds,
          [store.state.screeningLead?.runId],
          ...(store.state.diagnosticLeads || []).map(lead => [lead.runId]),
        ).filter(rid => !seenReceiptIds.has(rid));
        for (const rid of extraCandidateIds) {
          try {
            const rec = await this.backend.call("ka_research_status", { project: store.state.project, run_id: rid });
            if (rec.ok && typeof rec.run_id === "string" && rec.run_id.trim()) {
              receipts.push(rec);
              seenReceiptIds.add(rec.run_id.trim());
            }
          } catch {}
        }
        const sections = [text];
        const contractLines = renderContractLines(store.state.contract);
        if (contractLines.length) sections.push(contractLines.join("\n"));
        if (store.state.incumbent) sections.push(`## Final incumbent\n\n${JSON.stringify(store.state.incumbent, null, 2)}\n`);
        if (store.state.diagnosticLeads?.length) sections.push(`## Diagnostic leads (non-incumbent)\n\n${JSON.stringify(store.state.diagnosticLeads, null, 2)}\n`);
        if (receipts.length) sections.push(`## Actual run receipts at finish\n\n${JSON.stringify(receipts, null, 2)}\n`);
        const reportContent = sections.join("\n\n");
        const report = await store.file("report.md", reportContent);
        const reportSha = createHash("sha256").update(reportContent, "utf8").digest("hex");
        const relCycleDir = relative(store.state.project, store.directory).split(sep).join("/");
        const relReport = relative(store.state.project, report).split(sep).join("/");
        const supportingReceipts: Payload[] = [];
        const attemptReceipts: Payload[] = [];
        for (const rec of receipts) {
          if (isSupportingReceipt(rec)) supportingReceipts.push(rec);
          else if (typeof rec.run_id === "string" && rec.run_id.trim()) attemptReceipts.push(rec);
        }
        const supportingRunIds = mergeRunIds(supportingReceipts.map(r => (typeof r.run_id === "string" ? r.run_id : undefined)));
        const supportingRunIdSet = new Set(supportingRunIds);
        const attemptRunIds = new Set(mergeRunIds(attemptReceipts.map(r => (typeof r.run_id === "string" ? r.run_id : undefined))));
        const incExplicitRunIds = new Set(
          mergeRunIds([store.state.incumbent?.runId], store.state.incumbent?.confirmationRunIds),
        );
        const unmatchedRequestKeys = Array.from(
          new Set(store.state.requests.filter(req => !req.runId).map(req => req.key)),
        );
        const claimEntries = (store.state.ledger || []).map(entry => {
          const roundPrefix = `${store.state.id}-r${String(entry.round).padStart(4, "0")}-`;
          const shortPrefix = `${store.state.id}-r${entry.round}-`;
          const requestRuns = store.state.requests
            .filter(req => req.round === entry.round || req.key.startsWith(roundPrefix) || req.key.startsWith(shortPrefix))
            .map(req => req.runId);
          const incRuns = store.state.incumbent?.round === entry.round
            ? [store.state.incumbent.runId, ...(store.state.incumbent.confirmationRunIds || [])]
            : [];
          const matchedRun = mergeRunIds(entry.runIds, requestRuns, incRuns).filter(
            rid => !attemptRunIds.has(rid) || incExplicitRunIds.has(rid),
          );
          const matchedAttempts = mergeRunIds(entry.runIds, requestRuns).filter(rid => attemptRunIds.has(rid));
          const roundLocation = entry.result?.trim()
            ? `${relCycleDir}/${entry.result.trim()}`
            : `${relCycleDir}/ledger.md`;
          return {
            claim_id: `R${entry.round}`,
            location: roundLocation,
            statement: entry.summary,
            direction: entry.direction,
            intent: entry.intent,
            scope_status: entry.scopeStatus || "original",
            outcome: entry.outcome,
            metric: entry.metric,
            run_ids: matchedRun,
            ...(matchedAttempts.length ? { attempt_run_ids: matchedAttempts } : {}),
            artifact: entry.artifact,
            result: entry.result,
          };
        });
        const finalRunIds = mergeRunIds(
          supportingRunIds,
          ...claimEntries.map(claim => claim.run_ids),
          [store.state.incumbent?.runId],
          store.state.incumbent?.confirmationRunIds,
        ).filter(rid => !attemptRunIds.has(rid) || incExplicitRunIds.has(rid));
        claimEntries.push({
          claim_id: "FINAL",
          location: relReport,
          statement: summarizeHandover(text),
          direction: store.state.ledger?.at(-1)?.direction,
          intent: store.state.ledger?.at(-1)?.intent,
          scope_status: store.state.ledger?.at(-1)?.scopeStatus || "original",
          outcome: store.state.ledger?.at(-1)?.outcome || "completed",
          metric: store.state.incumbent?.metric,
          run_ids: finalRunIds,
          artifact: undefined,
          result: relReport,
        });
        const editorialGaps: string[] = [];
        const incRunId = store.state.incumbent?.runId?.trim() || "";
        if (store.state.incumbent && !incRunId) {
          editorialGaps.push("incumbent_missing_managed_run_id");
        } else if (store.state.incumbent && !supportingRunIdSet.has(incRunId)) {
          editorialGaps.push(`incumbent_run_not_completed:${incRunId}`);
        }
        if (!finalRunIds.length) {
          editorialGaps.push("no_managed_run_receipts_attached");
        }
        for (const key of unmatchedRequestKeys) {
          editorialGaps.push(`unmatched_request_key:${key}`);
        }
        const claimMapPath = await store.file("claim-map.json", JSON.stringify({
          schema_version: 1,
          cycle_id: store.state.id,
          goal: store.state.goal,
          report_path: relReport,
          report_sha256: reportSha,
          incumbent: store.state.incumbent || null,
          diagnostic_leads: store.state.diagnosticLeads || [],
          claims: claimEntries,
          embedded_run_receipts: supportingReceipts,
          attempt_receipts: attemptReceipts,
          editorial_gaps: editorialGaps,
        }, null, 2) + "\n");
        const claimMapVerification = await this.verifyClaimMap(store.state.project, claimMapPath);
        if (!this.active) {
          await this.closing;
          this.restore();
          return {
            ok: true,
            status: store.state.status,
            report_path: report,
            claim_map_path: claimMapPath,
            claim_map_verification: claimMapVerification,
          };
        }
        store.state.status = "completed"; store.state.phase = "ready"; await store.save(); this.restore();
        return {
          ok: true,
          status: "completed",
          report_path: report,
          claim_map_path: claimMapPath,
          claim_map_verification: claimMapVerification,
        };
      } catch (error) { await this.interrupt(error); throw error; }
      finally {
        this.busy = false;
        if (!this.active) {
          this.restore();
          await this.releaseIfIdle(store);
        }
      }
    }
    this.busy = true;
    let finished!: () => void;
    this.investigation = new Promise<void>(resolve => { finished = resolve; });
    store.state.round += 1; store.state.phase = "executing";
    const operationSignal = AbortSignal.any([this.signal(ctx), ...(signal ? [signal] : [])]);
    let result = "", outcome = "completed", rawReply = "", resultAbs = "";
    let cleanWorkDir: string | undefined;
    const roundRequestKeys = new Set<string>();
    try {
      const workOrder = await store.file(store.roundPath("work-order.md"), text);
      await store.save();
      const contractLines = renderContractLines(store.state.contract);
      let prompt: string;
      if (options?.cleanReset) {
        cleanWorkDir = await safePath(store.directory, store.roundPath("clean-work"));
        await stageCleanResetWorkspace(store.state.project, cleanWorkDir, store.state.incumbent);
        const negatives = await recallNegativeResults(store.state.project);
        const negBlock = negatives.length
          ? "## Known Refuted Mechanisms (Negative Results — do not repeat)\n" +
            negatives.map(item => `- \`${item.record_id}\` (${item.title}; runs=${JSON.stringify(item.run_ids)}): ${item.summary}`).join("\n")
          : "";
        prompt = [
          [
            "## Clean-Artifact Structural Reset",
            `Your clean workspace (${cleanWorkDir}) is a fresh incumbent copy stripped of .git, prior sweep scripts, ledgers, workspace memory files, and narrative handovers.`,
            "Do NOT read prior round handovers, logs, or sessions, and do NOT rely on leftover scratch scripts from the main project directory.",
            "Keep code edits inside this clean workspace (pass the main Project path to `ka_experiment` with `cwd` inside this clean workspace) and clearly list winning changed files in `artifact.md` for adoption.",
          ].join("\n"),
          [
            `Project: ${store.state.project}`,
            `Clean workspace (cwd): ${cleanWorkDir}`,
            `Cycle: ${store.state.id}; round: ${store.state.round}`,
            `Request keys MUST begin with ${store.state.id}-`,
          ].join("\n"),
          `Goal and hard constraints:\n${store.state.goal}`,
          ...(contractLines.length ? [contractLines.join("\n")] : []),
          ...(normalizedStretchTarget
            ? [`Stretch target (pure quantitative target — zero prescribed method): ${normalizedStretchTarget}`]
            : []),
          ...(negBlock ? [negBlock] : []),
          `Output directory: ${join(store.directory, store.roundPath("."))}`,
          `Main artifact: ${join(store.directory, store.roundPath("artifact.md"))}`,
          `Work order file: ${workOrder}\n\n${text}`,
        ].join("\n\n");
      } else {
        const incumbentLine = store.state.incumbent
          ? `Protected incumbent (do not silently overwrite without restore path): ${JSON.stringify(store.state.incumbent)}`
          : "Protected incumbent: none recorded yet.";
        const directionLine = [
          options?.direction ? `Direction: ${options.direction}` : "",
          options?.intent ? `Intent: ${options.intent}` : "",
          options?.decision ? `Decision: ${options.decision}` : "",
          options?.scopeStatus ? `Scope: ${options.scopeStatus}` : "",
        ].filter(Boolean).join(" | ");
        prompt = [
          `Project: ${store.state.project}`, `Cycle: ${store.state.id}; round: ${store.state.round}`,
          ...(directionLine ? [directionLine] : []),
          ...(contractLines.length ? [contractLines.join("\n")] : []),
          incumbentLine,
          ...(normalizedStretchTarget
            ? [`Stretch target (pure quantitative target — zero prescribed method): ${normalizedStretchTarget}`]
            : []),
          `Request keys MUST begin with ${store.state.id}-`,
          `Goal and hard constraints:\n${store.state.goal}`,
          `Output directory: ${join(store.directory, store.roundPath("."))}`,
          `Main artifact: ${join(store.directory, store.roundPath("artifact.md"))}`,
          `Work order file: ${workOrder}\n\n${text}`,
        ].join("\n\n");
      }
      const worker = await this.worker("executor", prompt, {
        ctx, project: store.state.project, deadline: store.state.deadline,
        signal: operationSignal, tracker: this.tracker(roundRequestKeys), sessionDir: join(store.directory, store.roundPath("session")),
        ...(cleanWorkDir ? { workDir: cleanWorkDir, cleanReset: true } : {}),
      });
      rawReply = worker.text;
      result = worker.text + `\n\nPi session: ${worker.sessionFile || "in-memory"}\nReported model usage: ${JSON.stringify(worker.usage)}\n`;
      await this.waitRuns(operationSignal);
    } catch (error) {
      outcome = "partial";
      rawReply = (error as any).partialText || String(error);
      result = `Investigation incomplete: ${String(error)}\n\n${(error as any).partialText || ""}`;
      if (operationSignal.aborted && this.active) store.state.status = "interrupted";
      try { await this.stopRuns(); } catch (cleanup) { result += `\nCleanup still requires attention: ${String(cleanup)}\n`; }
    } finally {
      try {
        const [receipts, postGitRef] = await Promise.all([
          this.receipts().catch(error => [{ error: String(error) }]),
          gitHead(store.state.project),
        ]);
        const artifactRel = store.roundPath("artifact.md");
        const artifactAbs = join(store.directory, artifactRel);
        const hasArtifact = await access(artifactAbs).then(() => true, () => false);
        const artifactSummary = hasArtifact ? summarizeHandover(await readFile(artifactAbs, "utf8").catch(() => rawReply)) : summarizeHandover(rawReply);
        const cleanWorkLine = cleanWorkDir ? `Clean-reset workspace: ${cleanWorkDir}\n` : "";
        const resultRel = store.roundPath("result.md");
        resultAbs = await store.file(resultRel, result +
          `\n\nPrimary artifact: ${hasArtifact ? artifactAbs : "Unavailable; complete reply retained above."}\n` +
          cleanWorkLine +
          `\n\n## Actual run receipts\n\n${JSON.stringify(receipts, null, 2)}\n`);
        store.state.result = resultRel;
        const roundRunIds = mergeRunIds(
          store.state.requests
            .filter(req => roundRequestKeys.has(req.key) || req.round === store.state.round)
            .map(req => req.runId),
        );
        store.state.ledger = store.state.ledger || [];
        store.state.ledger.push({
          round: store.state.round,
          direction: options?.direction,
          intent: options?.intent,
          decision: options?.decision,
          scopeStatus: options?.scopeStatus,
          ...(options?.cleanReset ? { cleanReset: true } : {}),
          ...(normalizedStretchTarget ? { stretchTarget: normalizedStretchTarget } : {}),
          outcome,
          summary: artifactSummary,
          gitRef: postGitRef,
          ...(roundRunIds.length ? { runIds: roundRunIds } : {}),
          artifact: hasArtifact ? artifactRel : undefined,
          result: resultRel,
        });
        const counts = recomputeDirectionCounts(store.state.ledger);
        store.state.pivotsUsed = counts.pivotsUsed;
        store.state.supplementsByDirection = counts.supplementsByDirection;
        await store.saveLedger();
        store.state.phase = "ready"; await store.save();
      } catch (error) { await this.interrupt(error); throw error; }
      finally {
        this.busy = false;
        this.investigation = undefined;
        try {
          if (!this.active) {
            this.restore();
            await this.releaseIfIdle(store);
          }
        } finally {
          finished();
        }
      }
    }
    return { ok: true, outcome, result_path: resultAbs, ledger_path: join(store.directory, "ledger.md"), cycle_id: store.state.id, round: store.state.round };
  }

  private tracker(roundRequestKeys?: Set<string>): RunTracker {
    return {
      before: async args => {
        const store = this.store!;
        if (!this.active || this.cancellation.signal.aborted || Date.now() >= store.state.deadline) throw new Error("Research stopped or timed out");
        if (args.project !== store.state.project) throw new Error("Experiment project differs from research project");
        if (typeof args.idempotency_key !== "string" || !args.idempotency_key.startsWith(`${store.state.id}-`)) throw new Error("Use the research cycle request-key prefix");
        const existing = store.state.requests.find(request => request.key === args.idempotency_key);
        if (!existing && store.state.launches >= store.state.maxLaunches) throw new Error("Experiment launch-request budget exhausted");
        const pending = await this.receipts();
        if (!this.active || this.cancellation.signal.aborted || Date.now() >= store.state.deadline) throw new Error("Research stopped or timed out");
        if (pending.some(receipt => receipt.run_id && receipt.run_id !== existing?.runId && !TERMINAL.has(receipt.status))) throw new Error("An owned experiment is still running; observe it before another launch");
        roundRequestKeys?.add(args.idempotency_key);
        if (!existing) { store.state.launches += 1; store.state.requests.push({ key: args.idempotency_key, round: store.state.round }); }
        await store.save();
      },
      after: async (args, result) => {
        const request = this.store!.state.requests.find(item => item.key === args.idempotency_key)!;
        roundRequestKeys?.add(args.idempotency_key);
        if (result.run_id) request.runId = result.run_id;
        await this.store!.save();
        if (!this.active && request.runId) await this.backend.call("ka_experiment", { project: this.store!.state.project, action: "stop", run_id: request.runId });
      },
    };
  }

  private async verifyClaimMap(
    project: string,
    claimMapPath: string,
  ): Promise<{ checked: boolean; ok: boolean; issues: string[]; reason?: string }> {
    const manifestPath = join(project, "Kvasir-agent", "research.yaml");
    const hasManifest = await access(manifestPath).then(() => true, () => false);
    if (!hasManifest) {
      return { checked: false, ok: false, issues: [], reason: "kvasir_not_initialized" };
    }
    try {
      const canonicalProject = await realpath(project);
      const relClaimMap = relative(canonicalProject, await realpath(claimMapPath)).split(sep).join("/");
      const script = [
        "import json, sys",
        "sys.path.insert(0, sys.argv[1])",
        "from kvasir_agent.services.evidence import EvidenceService",
        "print(json.dumps(EvidenceService(sys.argv[2]).verify_claim_map_file(sys.argv[3])))",
      ].join("\n");
      const { stdout } = await execFileAsync(
        this.backend.python,
        ["-c", script, PACKAGE_ROOT, canonicalProject, relClaimMap],
        {
          cwd: PACKAGE_ROOT,
          timeout: 10_000,
          maxBuffer: 512 * 1024,
          env: { ...process.env, PYTHONDONTWRITEBYTECODE: "1" },
        },
      );
      const parsed = JSON.parse(stdout) as { checked?: unknown; ok?: unknown; issues?: unknown; reason?: unknown };
      return {
        checked: Boolean(parsed.checked),
        ok: Boolean(parsed.ok),
        issues: Array.isArray(parsed.issues) ? parsed.issues.map(String) : [],
        ...(typeof parsed.reason === "string" ? { reason: parsed.reason } : {}),
      };
    } catch (error) {
      return { checked: false, ok: false, issues: [String(error).slice(0, 200)] };
    }
  }

  private async receipts(): Promise<Payload[]> {
    const store = this.store!;
    const receipts = [];
    for (const request of store.state.requests) {
      if (!request.runId) {
        const found = await this.backend.lookup(store.state.project, request.key);
        if (!found.ok) throw new Error(found.error || "Cannot recover experiment identity");
        if (found.run) request.runId = found.run.run_id;
      }
      if (request.runId) {
        const receipt = await this.backend.call("ka_research_status", { project: store.state.project, run_id: request.runId });
        if (!receipt.ok) throw new Error(receipt.error || "Cannot read experiment state");
        receipts.push(receipt);
      }
    }
    return receipts;
  }

  private async stopRuns(store = this.store) {
    if (!store) return;
    const failures: string[] = [];
    for (const request of store.state.requests) {
      try {
        if (!request.runId) {
          const found = await this.backend.lookup(store.state.project, request.key);
          if (!found.ok) throw new Error(found.error || "Cannot recover experiment identity");
          if (found.run) request.runId = found.run.run_id;
        }
        if (request.runId) {
          const result = await this.backend.call("ka_experiment", { project: store.state.project, action: "stop", run_id: request.runId });
          if (!result.ok) throw new Error(result.error || "Cannot stop experiment");
        }
      } catch (error) { failures.push(`${request.runId || request.key}: ${String(error)}`); }
    }
    await store.save();
    if (failures.length) throw new Error(failures.join("; "));
  }

  private async waitRuns(signal: AbortSignal) {
    while (true) {
      if (signal.aborted) throw new Error("Investigation cancelled");
      if (Date.now() >= this.store!.state.deadline) { await this.stopRuns(); throw new Error("Research time budget exhausted"); }
      if (!(await this.receipts()).some(receipt => !TERMINAL.has(receipt.status))) return;
      await new Promise<void>(resolve => { const timer = setTimeout(done, 2000); function done() { clearTimeout(timer); signal.removeEventListener("abort", done); resolve(); } signal.addEventListener("abort", done, { once: true }); });
    }
  }

  private async limit(release = true) {
    const store = this.store!;
    store.state.status = "limited";
    const inc = store.state.incumbent ? `\nCurrent incumbent: ${JSON.stringify(store.state.incumbent)}\n` : "";
    const lastResult = store.state.result
      ? await store.resolvePath(store.state.result).catch(() => store.state.result!)
      : join(store.directory, store.roundPath("result.md"));
    await store.file("report.md", `Research budget exhausted.\n\nLast result: ${lastResult}${inc}\nLedger: ${join(store.directory, "ledger.md")}\nAn interrupted investigation may still be saving its partial handover.\n`);
    await store.save(); this.restore();
    if (release) await this.releaseIfIdle(store);
  }

  private async prepare(ctx: ExtensionContext) {
    if (this.preparing) return this.preparing;
    const store = this.store;
    this.preparing = this.prepareObservation(ctx).catch(async error => { await this.interrupt(error); throw error; })
      .finally(async () => {
        this.preparing = undefined;
        await this.releaseIfIdle(store);
      });
    return this.preparing;
  }

  private async prepareObservation(ctx: ExtensionContext) {
    const store = this.store!;
    if (!this.active) return;
    if (store.state.pauseRequested) { store.state.status = "paused"; await store.save(); this.restore(); return; }
    if (store.exhausted()) { await this.limit(); return; }
    store.state.phase = "preparing"; await store.save();
    const [receipts, git, negatives] = await Promise.all([
      this.receipts(),
      gitSnapshot(store.state.project),
      recallNegativeResults(store.state.project),
    ]);
    const prevResultAbs = store.state.result ? await store.resolvePath(store.state.result) : undefined;
    const previous = prevResultAbs ? await readFile(prevResultAbs, "utf8") : "No prior investigation.";
    const ledgerText = renderLedger(store.state);
    const { policy: pivotPolicy, maxPivots, maxSupplementsPerDirection } = contractLimits(store.state);
    const selectionGoal = store.state.goal;
    const negBlock = negatives.length
      ? `## Known Refuted / Negative Results (Project Memory)\n` + negatives.map(item => `- \`${item.record_id}\` (${item.title}; runs=${JSON.stringify(item.run_ids)}): ${item.summary}`).join("\n")
      : "";
    const facts = (runs: Payload[]) => [
      `Goal and user constraints:\n${store.state.goal}`,
      `Project: ${store.state.project}\nCycle directory: ${store.directory}\nRound completed: ${store.state.round}/${store.state.maxRounds}\nRemaining milliseconds: ${Math.max(0, store.state.deadline - Date.now())}\nLaunch requests: ${store.state.launches}/${store.state.maxLaunches}\nDirection guardrails: pivot_policy=${pivotPolicy}, pivots=${store.state.pivotsUsed || 0}/${maxPivots ?? "unlimited"}, max_supplements_per_direction=${maxSupplementsPerDirection ?? "unlimited"}\nRecovery note: ${store.state.error || "none"}\nPrevious result path: ${prevResultAbs || "none"}\nLedger path: ${join(store.directory, "ledger.md")}`,
      `## Cross-round ledger and incumbent\n${ledgerText.trim()}`,
      ...(negBlock ? [negBlock] : []),
      `## Read-only Git workspace summary\n${git.summary}`,
      `## Actual experiment receipts\n${JSON.stringify(runs)}`,
      `## Preceding handover excerpt (read full file at path above if shortened)\n${previous.slice(0, 6_000)}`,
    ].join("\n\n");
    let assessment = "Critic unavailable; decide from actual files and results.", evidence = "";
    try {
      const result = await this.worker("critic", facts(receipts), { ctx, project: store.state.project, deadline: store.state.deadline, signal: this.signal(ctx) });
      assessment = result.text;
      evidence = await loadSelectedEvidence(store.state.project, assessment, result.evidence);
    } catch (error) { assessment += `\n${String(error)}`; }
    if (!this.active || this.signal(ctx).aborted) {
      if (this.active) { store.state.status = "interrupted"; await store.save(); this.restore(); }
      return;
    }
    if (store.exhausted()) { await this.limit(); return; }
    if (store.state.goal !== selectionGoal) assessment += "\n\nUser instructions changed during selection; follow the latest goal above.";
    const currentReceipts = receipts.some(receipt => !TERMINAL.has(receipt.status)) ? await this.receipts() : receipts;
    if (!this.active) { this.restore(); return; }
    const next = `rounds/${String(store.state.round + 1).padStart(4, "0")}`;
    const assessmentPath = await store.file(`${next}/assessment.md`, assessment + "\n\n## Original evidence\n" + evidence);
    const policy = await readFile(new URL("../../policies/actor.md", import.meta.url), "utf8");
    this.observation = `${policy}\n\n${facts(currentReceipts)}\n\n## Advisory critique\n${assessment}\nCritique file: ${assessmentPath}\n\n## Original selected evidence\n${evidence}\n`;
    const observationRel = `${next}/observation.md`;
    await store.file(observationRel, this.observation);
    if (!this.active) { this.restore(); return; }
    store.state.observation = observationRel;
    store.state.phase = "deciding"; await store.save();
    if (this.active) this.activate();
    else this.restore();
  }
}
