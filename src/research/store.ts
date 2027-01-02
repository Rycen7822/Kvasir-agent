import { randomUUID } from "node:crypto";
import { link, lstat, mkdir, readFile, realpath, rename, unlink, writeFile } from "node:fs/promises";
import { dirname, join, relative, resolve, sep } from "node:path";

export type CycleStatus = "active" | "paused" | "stopped" | "completed" | "limited" | "interrupted";
export type CycleIntent = "explore_new" | "refine_incumbent" | "discriminate" | "verify_robustness" | "challenge_probe" | "surgical_repair" | "explain_fixed";
export type CycleDecision = "continue" | "supplement" | "pivot" | "stop_inconclusive" | "stop_refuted";
export type CycleScopeStatus = "original" | "narrowed_diagnostic" | "secondary_only";
export type CyclePivotPolicy = "allow_alternatives" | "fixed_method" | "replication";

export const DEFAULT_MAX_PIVOTS = 1;
export const DEFAULT_MAX_SUPPLEMENTS_PER_DIRECTION = 1;
export const MAX_RECALLED_NEGATIVE_RESULTS = 10;
export const RUN_ID_RE = /^[A-Za-z0-9_-]{1,80}$/;
const VALID_PIVOT_POLICIES = new Set<CyclePivotPolicy>(["allow_alternatives", "fixed_method", "replication"]);
const LOCK_CORRUPT_GRACE_MS = 250;
const LOCK_MAX_ATTEMPTS = 40;

type LockInspection =
  | { state: "missing" }
  | { state: "live"; pid: number }
  | { state: "stale" }
  | { state: "corrupt"; signature: string; ageMs: number };

async function inspectLockFile(path: string): Promise<LockInspection> {
  let st;
  try {
    st = await lstat(path);
  } catch (error) {
    if ((error as NodeJS.ErrnoException).code === "ENOENT") return { state: "missing" };
    throw error;
  }
  const signature = `${st.dev}:${st.ino}:${st.size}:${st.mtimeMs}`;
  const ageMs = Date.now() - st.mtimeMs;
  if (!st.isFile()) return { state: "corrupt", signature, ageMs };
  let raw: string;
  try {
    raw = await readFile(path, "utf8");
  } catch (error) {
    if ((error as NodeJS.ErrnoException).code === "ENOENT") return { state: "missing" };
    throw error;
  }
  if (!raw.trim()) return { state: "corrupt", signature, ageMs };
  let owner: unknown;
  try {
    owner = JSON.parse(raw);
  } catch {
    return { state: "corrupt", signature, ageMs };
  }
  const pid = (owner as { pid?: unknown })?.pid;
  if (typeof pid !== "number" || !Number.isInteger(pid) || pid <= 0) {
    return { state: "corrupt", signature, ageMs };
  }
  try {
    process.kill(pid, 0);
    return { state: "live", pid };
  } catch (probe) {
    const code = (probe as NodeJS.ErrnoException).code;
    if (code === "ESRCH") return { state: "stale" };
    if (code === "EPERM") return { state: "live", pid };
    throw probe;
  }
}

function sleepMs(ms: number): Promise<void> {
  return new Promise(resolvePromise => setTimeout(resolvePromise, ms));
}

export function isValidRunId(id: string): boolean {
  return RUN_ID_RE.test(id);
}

export interface CycleContract {
  primaryPrediction?: string;
  strongestComparator?: string;
  successCriterion?: string;
  falsificationCriterion?: string;
  pivotPolicy?: CyclePivotPolicy;
  maxPivots?: number;
  maxSupplementsPerDirection?: number;
  backupDirections?: string[];
}
export interface CycleIncumbent {
  round: number;
  summary: string;
  metric?: string;
  runId?: string;
  confirmationRunIds?: string[];
  candidatePath?: string;
  gitRef?: string;
}
export interface CycleDiagnosticLead extends CycleIncumbent {
  scope?: string;
}
export interface CycleLedgerEntry {
  round: number;
  direction?: string;
  intent?: string;
  decision?: CycleDecision;
  scopeStatus?: CycleScopeStatus;
  cleanReset?: boolean;
  stretchTarget?: string;
  outcome: string;
  summary: string;
  metric?: string;
  incumbent?: boolean;
  gitRef?: string;
  runIds?: string[];
  artifact?: string;
  result: string;
}
export interface CycleState {
  version: 1; id: string; project: string; goal: string; status: CycleStatus;
  phase: "preparing" | "deciding" | "executing" | "ready";
  round: number; maxRounds: number; startedAt?: number; deadline: number; maxLaunches: number; launches: number;
  requests: Array<{ key: string; runId?: string; round?: number }>;
  previousTools: string[]; pauseRequested: boolean; sessionFile?: string;
  observation?: string; result?: string; error?: string;
  contract?: CycleContract;
  pivotsUsed?: number;
  supplementsByDirection?: Record<string, number>;
  incumbent?: CycleIncumbent;
  screeningLead?: CycleIncumbent;
  diagnosticLeads?: CycleDiagnosticLead[];
  ledger?: CycleLedgerEntry[];
}

export function normalizeContract(raw: Record<string, unknown> | undefined): CycleContract | undefined {
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) return undefined;
  const out: CycleContract = {};
  const str = (a: string, b: string) => {
    const val = raw[a] ?? raw[b];
    return typeof val === "string" && val.trim() ? val.trim() : undefined;
  };
  const int = (a: string, b: string, max: number) => {
    const val = raw[a] ?? raw[b];
    if (val === undefined) return undefined;
    if (typeof val !== "number" || !Number.isInteger(val) || val < 0 || val > max) {
      throw new Error(`Invalid contract integer field ${a}`);
    }
    return val;
  };
  const primaryPrediction = str("primaryPrediction", "primary_prediction");
  const strongestComparator = str("strongestComparator", "strongest_comparator");
  const successCriterion = str("successCriterion", "success_criterion");
  const falsificationCriterion = str("falsificationCriterion", "falsification_criterion");
  const policyRaw = raw.pivotPolicy ?? raw.pivot_policy;
  if (policyRaw !== undefined) {
    if (typeof policyRaw !== "string" || !VALID_PIVOT_POLICIES.has(policyRaw as CyclePivotPolicy)) {
      throw new Error("Invalid contract pivot_policy");
    }
    out.pivotPolicy = policyRaw as CyclePivotPolicy;
  }
  const maxPivots = int("maxPivots", "max_pivots", 20);
  const maxSup = int("maxSupplementsPerDirection", "max_supplements_per_direction", 10);
  const backupsRaw = raw.backupDirections ?? raw.backup_directions;
  if (backupsRaw !== undefined) {
    if (!Array.isArray(backupsRaw)) throw new Error("Invalid contract backup_directions");
    const items = backupsRaw.filter((x): x is string => typeof x === "string" && x.trim().length > 0).map(x => x.trim());
    if (items.length) out.backupDirections = items.slice(0, 20);
  }
  if (primaryPrediction) out.primaryPrediction = primaryPrediction;
  if (strongestComparator) out.strongestComparator = strongestComparator;
  if (successCriterion) out.successCriterion = successCriterion;
  if (falsificationCriterion) out.falsificationCriterion = falsificationCriterion;
  if (maxPivots !== undefined) out.maxPivots = maxPivots;
  if (maxSup !== undefined) out.maxSupplementsPerDirection = maxSup;
  return Object.keys(out).length ? out : undefined;
}

export function contractLimits(state: CycleState): { policy: CyclePivotPolicy; maxPivots?: number; maxSupplementsPerDirection?: number } {
  const c = state.contract;
  if (!c || !Object.keys(c).length) {
    return { policy: "allow_alternatives" };
  }
  return {
    policy: c.pivotPolicy && VALID_PIVOT_POLICIES.has(c.pivotPolicy) ? c.pivotPolicy : "allow_alternatives",
    maxPivots: Number.isInteger(c.maxPivots) ? c.maxPivots! : DEFAULT_MAX_PIVOTS,
    maxSupplementsPerDirection: Number.isInteger(c.maxSupplementsPerDirection) ? c.maxSupplementsPerDirection! : DEFAULT_MAX_SUPPLEMENTS_PER_DIRECTION,
  };
}

export function recomputeDirectionCounts(ledger: CycleLedgerEntry[] | undefined): { pivotsUsed: number; supplementsByDirection: Record<string, number> } {
  let pivotsUsed = 0;
  const supplementsByDirection: Record<string, number> = {};
  for (const entry of ledger || []) {
    if (entry.decision === "pivot") pivotsUsed += 1;
    else if (entry.decision === "supplement") {
      const key = entry.direction?.trim() || "_default";
      supplementsByDirection[key] = (supplementsByDirection[key] || 0) + 1;
    }
  }
  return { pivotsUsed, supplementsByDirection };
}

export function validateDirectionGate(
  state: CycleState,
  opts: { direction?: string; decision?: CycleDecision; scopeStatus?: CycleScopeStatus; incumbent?: unknown },
): void {
  if (opts.incumbent && (opts.scopeStatus === "narrowed_diagnostic" || opts.scopeStatus === "secondary_only")) {
    throw new Error("Cannot promote incumbent under narrowed_diagnostic or secondary_only scope; record as diagnostic_lead instead.");
  }
  if (opts.decision !== "pivot" && opts.decision !== "supplement") return;
  const { policy, maxPivots, maxSupplementsPerDirection } = contractLimits(state);
  if (maxPivots === undefined && maxSupplementsPerDirection === undefined) return;
  const { pivotsUsed, supplementsByDirection } = recomputeDirectionCounts(state.ledger);
  if (opts.decision === "pivot") {
    if (policy === "fixed_method" || policy === "replication") {
      throw new Error(`Automatic pivot is disabled under pivot_policy='${policy}'.`);
    }
    if (maxPivots !== undefined && pivotsUsed >= maxPivots) {
      throw new Error(`Pivot budget exhausted (${pivotsUsed}/${maxPivots}); stop and report to user.`);
    }
  } else {
    const dirKey = opts.direction?.trim() || "_default";
    const used = supplementsByDirection[dirKey] || 0;
    if (maxSupplementsPerDirection !== undefined && used >= maxSupplementsPerDirection) {
      throw new Error(`Supplement budget exhausted for direction '${dirKey}' (${used}/${maxSupplementsPerDirection}); pivot or stop honestly.`);
    }
  }
}

export function renderContractLines(contract?: CycleContract): string[] {
  if (!contract || !Object.keys(contract).length) return [];
  const rows: Array<[string, string | number | undefined]> = [
    ["Primary prediction", contract.primaryPrediction],
    ["Strongest comparator", contract.strongestComparator],
    ["Success criterion", contract.successCriterion],
    ["Falsification criterion", contract.falsificationCriterion],
    ["Pivot policy", contract.pivotPolicy],
    ["Max pivots", contract.maxPivots],
    ["Max supplements per direction", contract.maxSupplementsPerDirection],
    ["Backup directions", contract.backupDirections?.length ? contract.backupDirections.join(", ") : undefined],
  ];
  return [
    "## Frozen Target Contract (Immutable)",
    "",
    ...rows.filter(([, val]) => val !== undefined).map(([label, val]) => `- **${label}**: ${val}`),
  ];
}

export function renderTask(goal: string, contract?: CycleContract): string {
  const contractLines = renderContractLines(contract);
  return contractLines.length ? [goal, "", ...contractLines].join("\n") : goal;
}

export async function recallNegativeResults(project: string): Promise<Array<{ record_id: string; title: string; run_ids: string[]; summary: string }>> {
  try {
    const indexPath = join(project, "Kvasir-agent", "research", "index.json");
    const parsed = JSON.parse(await readFile(indexPath, "utf8")) as { entries?: Array<Record<string, any>> };
    if (!Array.isArray(parsed.entries)) return [];
    const out: Array<{ record_id: string; title: string; run_ids: string[]; summary: string }> = [];
    for (let i = parsed.entries.length - 1; i >= 0; i--) {
      const entry = parsed.entries[i];
      if (!entry || entry.kind !== "negative_result") continue;
      let summary = typeof entry.summary === "string" ? entry.summary : "";
      if (!summary && typeof entry.record_path === "string") {
        try {
          const rec = JSON.parse(await readFile(entry.record_path, "utf8")) as { document?: { metadata?: Record<string, unknown> } };
          const meta = rec.document?.metadata || {};
          summary = [meta.falsified_prediction, meta.observation, meta.scope]
            .filter((x): x is string => typeof x === "string" && x.trim().length > 0)
            .map(x => x.trim())
            .join(" | ")
            .slice(0, 180);
        } catch {
          summary = "";
        }
      }
      out.push({
        record_id: String(entry.record_id || ""),
        title: String(entry.title || ""),
        run_ids: Array.isArray(entry.run_ids) ? entry.run_ids.map(String) : [],
        summary: summary || String(entry.title || ""),
      });
      if (out.length >= MAX_RECALLED_NEGATIVE_RESULTS) break;
    }
    return out;
  } catch {
    return [];
  }
}

export function stagnationNotice(ledger: CycleLedgerEntry[] | undefined): string {
  if (!ledger || ledger.length < 2) return "";
  const lastDir = ledger.at(-1)?.direction?.trim() || "";
  let sameDirStreak = 0, unimprovedStreak = 0, sameOpen = Boolean(lastDir);
  for (let i = ledger.length - 1; i >= 0; i--) {
    const entry = ledger[i];
    const isOrigInc = Boolean(entry.incumbent) && (entry.scopeStatus || "original") === "original";
    if (isOrigInc || entry.decision === "pivot") break;
    unimprovedStreak++;
    if (sameOpen && entry.direction?.trim() === lastDir) sameDirStreak++;
    else sameOpen = false;
  }
  if (sameDirStreak >= 2) {
    return `Stagnation notice: ${sameDirStreak} consecutive rounds stayed in direction "${lastDir}" without updating the incumbent; prefer a discriminating experiment, structural pivot, clean-artifact reset (clean_reset: true with an optional pure-numeric stretch_target, zero algorithmic prose, so the next Executor runs in a clean incumbent workspace stripped of prior sweep scripts and narrative handovers), or calibrated stopping.`;
  }
  if (unimprovedStreak >= 2) {
    const label = lastDir || "unspecified";
    return `Stagnation notice: ${unimprovedStreak} consecutive rounds made no original-target incumbent progress (latest direction "${label}", without a counted pivot); avoid relabeling or scope narrowing — run a decisive comparison, pivot within budget, trigger clean_reset: true (with an optional pure-numeric stretch_target, zero algorithmic prose, so the next Executor runs in a clean incumbent workspace stripped of prior sweep scripts and narrative handovers), or stop honestly.`;
  }
  return "";
}

export function metaReviewNotice(state: CycleState): string {
  const entries = state.ledger || [];
  if (!entries.length) return "";
  let refineStreak = 0;
  for (let i = entries.length - 1; i >= 0; i--) {
    const entry = entries[i];
    if (entry.decision === "pivot" || entry.intent !== "refine_incumbent") break;
    refineStreak++;
  }
  const reasons: string[] = [];
  if (refineStreak >= 2) {
    reasons.push(`${refineStreak} consecutive refine_incumbent rounds (check for exploration collapse)`);
  }
  const completed = entries.length;
  const budgetHits: string[] = [];
  if (state.maxRounds > 0 && completed * 2 >= state.maxRounds) {
    budgetHits.push(`rounds ${completed}/${state.maxRounds}`);
  }
  if (state.maxLaunches > 0 && state.launches * 2 >= state.maxLaunches) {
    budgetHits.push(`launches ${state.launches}/${state.maxLaunches}`);
  }
  if (
    typeof state.startedAt === "number" &&
    Number.isFinite(state.startedAt) &&
    state.deadline > state.startedAt &&
    Date.now() >= state.startedAt + (state.deadline - state.startedAt) / 2
  ) {
    budgetHits.push("time >=50%");
  }
  if (budgetHits.length) {
    reasons.push(`budget >=50% used (${budgetHits.join(", ")})`);
  }
  const inc = state.incumbent;
  const untestedIncumbent = Boolean(inc) && !entries.some(
    e => e.round >= inc!.round && (e.intent === "challenge_probe" || e.intent === "verify_robustness"),
  );
  if (untestedIncumbent && completed - inc!.round >= 2) {
    reasons.push(`incumbent from round ${inc!.round} unchallenged for ${completed - inc!.round} rounds (consider challenge_probe)`);
  }
  if (!reasons.length) return "";
  const challengeHint = untestedIncumbent ? " running a challenge_probe hard-case stress test against the current incumbent," : "";
  return `Meta-review notice (${reasons.join("; ")}): audit whether recent moves are Tier-2 tweaks masking exploration collapse, whether any failed run left an unacted-on insight or untested Tier-1 structural hypothesis, and whether${challengeHint} triggering clean_reset: true (with an optional pure-numeric stretch_target, zero algorithmic prose, so the next Executor runs in a clean incumbent workspace stripped of prior sweep scripts and narrative handovers), revisiting literature, or calibrated stopping beats another local iteration.`;
}

function cell(value: string | undefined, max = 90): string {
  return (value || "-").replace(/[\r\n|]+/g, " ").trim().slice(0, max) || "-";
}

function leadDetails(lead: CycleDiagnosticLead, full = false, includeRound = true): string {
  return [
    includeRound ? `round ${lead.round}` : "",
    lead.scope ? `scope=${lead.scope}` : "",
    lead.metric ? `metric=${lead.metric}` : "",
    lead.runId ? `run=${lead.runId}` : "",
    ...(full ? [lead.gitRef ? `git=${lead.gitRef}` : "", lead.candidatePath ? `path=${lead.candidatePath}` : ""] : []),
  ].filter(Boolean).join(", ");
}

export function renderLedger(state: CycleState): string {
  const lines = ["# Research Cycle Ledger", ""];
  if (state.incumbent) {
    lines.push(`- **Current incumbent**: ${state.incumbent.summary} (${leadDetails(state.incumbent, true)})`);
  } else {
    lines.push("- **Current incumbent**: none recorded");
  }
  if (state.screeningLead) {
    lines.push(`- **Screening lead (unconfirmed)**: ${state.screeningLead.summary} (${leadDetails(state.screeningLead)})`);
  }
  const { policy, maxPivots, maxSupplementsPerDirection } = contractLimits(state);
  const pivotsUsed = state.pivotsUsed || 0;
  const supMap = state.supplementsByDirection || {};
  if (state.contract || pivotsUsed > 0 || Object.keys(supMap).length > 0) {
    const pivLimit = maxPivots ?? "unlimited";
    const supLimit = maxSupplementsPerDirection ?? "unlimited";
    const supText = Object.entries(supMap).sort(([a], [b]) => a.localeCompare(b)).map(([k, v]) => `${k}=${v}/${supLimit}`).join(", ") || "none";
    lines.push(`- **Direction guardrails**: pivot_policy=${policy}, pivots=${pivotsUsed}/${pivLimit}, supplements=[${supText}]`);
  }
  const leads = state.diagnosticLeads || [];
  if (leads.length) {
    const latest = leads.at(-1)!;
    const detail = leadDetails(latest, true, false);
    lines.push(`- **Diagnostic leads (non-incumbent)**: ${leads.length} recorded (latest r${latest.round}: ${latest.summary}${detail ? `; ${detail}` : ""})`);
  }
  const warning = stagnationNotice(state.ledger);
  if (warning) lines.push(`- **Warning**: ${warning}`);
  const metaNotice = metaReviewNotice(state);
  if (metaNotice) lines.push(`- **Meta-review**: ${metaNotice}`);
  const contractLines = renderContractLines(state.contract);
  if (contractLines.length) lines.push("", ...contractLines);
  const entries = state.ledger || [];
  if (!entries.length) {
    lines.push("", "No completed rounds yet.");
    return lines.join("\n") + "\n";
  }
  lines.push(
    "",
    "| Round | Direction | Intent | Decision | Scope | Outcome | Metric | Incumbent | Git | Summary |",
    "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |",
    ...entries.map(e => {
      const intentCell = e.cleanReset
        ? (e.intent ? `${e.intent} [clean_reset]` : "[clean_reset]")
        : e.intent;
      const summaryCell = e.stretchTarget
        ? `target=${cell(e.stretchTarget, 160)}; ${cell(e.summary, 90)}`
        : cell(e.summary, 90);
      return `| ${e.round} | ${cell(e.direction, 32)} | ${cell(intentCell, 36)} | ${cell(e.decision, 18)} | ${cell(e.scopeStatus, 20)} | ${cell(e.outcome, 16)} | ${cell(e.metric, 28)} | ${e.incumbent ? "yes" : "-"} | ${cell(e.gitRef, 12)} | ${summaryCell} |`;
    }),
  );
  return lines.join("\n") + "\n";
}

export async function safePath(root: string, path: string): Promise<string> {
  if (!path || path.includes("\0") || path.includes("\\")) throw new Error("Invalid research path");
  const canonicalRoot = resolve(root);
  const target = resolve(canonicalRoot, path);
  const rel = relative(canonicalRoot, target);
  if (!rel || rel === ".." || rel.startsWith(`..${sep}`) || canonicalRoot === target) throw new Error("Invalid research path");
  let cursor = target;
  while (true) {
    try { if ((await lstat(cursor)).isSymbolicLink()) throw new Error("Research paths cannot be symlinks"); }
    catch (error) { if ((error as NodeJS.ErrnoException).code !== "ENOENT") throw error; }
    if (cursor === canonicalRoot) break;
    const parent = dirname(cursor);
    if (parent === cursor) throw new Error("Research path escapes root");
    cursor = parent;
  }
  return target;
}

export async function normalizeCyclePath(root: string, path: string): Promise<string> {
  const target = await safePath(root, path);
  return relative(resolve(root), target).split(sep).join("/");
}

export class CycleStore {
  private writing: Promise<unknown> = Promise.resolve();
  private locked = false;
  private lockToken?: string;
  readonly directory: string;
  readonly state: CycleState;
  constructor(directory: string, state: CycleState) { this.directory = directory; this.state = state; }
  get isLocked() { return this.locked; }

  static async create(
    project: string,
    goal: string,
    limits: { rounds: number; minutes: number; launches: number },
    tools: string[],
    contract?: CycleContract,
  ) {
    const canonical = await realpath(project);
    const id = `c_${randomUUID().replaceAll("-", "").slice(0, 16)}`;
    const directory = await safePath(canonical, `Kvasir-agent/research/cycles/${id}`);
    await mkdir(directory, { recursive: true });
    const now = Date.now();
    const state: CycleState = {
      version: 1, id, project: canonical, goal, status: "active", phase: "preparing", round: 0,
      maxRounds: limits.rounds, startedAt: now, deadline: now + limits.minutes * 60_000,
      maxLaunches: limits.launches, launches: 0, requests: [], previousTools: tools, pauseRequested: false,
      pivotsUsed: 0, supplementsByDirection: {}, diagnosticLeads: [], ledger: [],
    };
    if (contract) state.contract = contract;
    const store = new CycleStore(directory, state);
    await store.acquire();
    try { await store.file("task.md", renderTask(goal, contract)); await store.file("ledger.md", renderLedger(store.state)); await store.save(); }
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
        (state.startedAt !== undefined && !Number.isFinite(state.startedAt)) ||
        !Number.isInteger(state.maxRounds) || state.maxRounds <= 0 ||
        !Number.isInteger(state.maxLaunches) || state.maxLaunches <= 0 ||
        !Number.isInteger(state.launches) || state.launches < 0 ||
        !Array.isArray(state.requests) || state.requests.some(request => !request || typeof request.key !== "string" ||
          !request.key.startsWith(`${id}-`) ||
          (request.runId !== undefined && request.runId !== null && typeof request.runId !== "string") ||
          (request.round !== undefined && request.round !== null && (!Number.isInteger(request.round) || request.round < 0))) ||
        !Array.isArray(state.previousTools) || state.previousTools.some(tool => typeof tool !== "string") ||
        (state.ledger !== undefined && !Array.isArray(state.ledger)) ||
        (state.diagnosticLeads !== undefined && !Array.isArray(state.diagnosticLeads)) ||
        (state.pivotsUsed !== undefined && (!Number.isInteger(state.pivotsUsed) || state.pivotsUsed < 0)) ||
        (state.incumbent !== undefined && state.incumbent !== null && (!state.incumbent || typeof state.incumbent.summary !== "string"))) {
      throw new Error("Invalid research state");
    }
    if (state.incumbent === null) delete state.incumbent;
    for (const request of state.requests) {
      if (request.runId === null) delete request.runId;
      if (request.round === null) delete request.round;
    }
    if (!state.ledger) state.ledger = [];
    if (state.pivotsUsed === undefined) state.pivotsUsed = 0;
    if (!state.supplementsByDirection) state.supplementsByDirection = {};
    if (!state.diagnosticLeads) state.diagnosticLeads = [];
    if (state.result === null) {
      delete state.result;
    } else if (state.result !== undefined) {
      if (typeof state.result !== "string") throw new Error("Invalid research state");
      state.result = await normalizeCyclePath(directory, state.result);
    }
    if (state.observation === null) {
      delete state.observation;
    } else if (state.observation !== undefined) {
      if (typeof state.observation !== "string") throw new Error("Invalid research state");
      state.observation = await normalizeCyclePath(directory, state.observation);
    }
    for (const entry of state.ledger) {
      if (!entry || typeof entry !== "object") throw new Error("Invalid research state");
      if (entry.result !== undefined && entry.result !== null) {
        if (typeof entry.result !== "string") throw new Error("Invalid research state");
        entry.result = await normalizeCyclePath(directory, entry.result);
      }
      if (entry.artifact === null) {
        delete entry.artifact;
      } else if (entry.artifact !== undefined) {
        if (typeof entry.artifact !== "string") throw new Error("Invalid research state");
        entry.artifact = await normalizeCyclePath(directory, entry.artifact);
      }
      if (entry.runIds === null) {
        delete entry.runIds;
      } else if (entry.runIds !== undefined) {
        if (!Array.isArray(entry.runIds) || entry.runIds.some(rid => typeof rid !== "string")) {
          throw new Error("Invalid research state");
        }
      }
    }
    return new CycleStore(directory, state);
  }

  resolvePath(path: string): Promise<string> { return safePath(this.directory, path); }

  async acquire(): Promise<void> {
    const lockPath = join(this.directory, "writer.lock");
    const recoverPath = join(this.directory, "writer.lock.recover");
    const token = randomUUID();
    const tmpPath = join(this.directory, `writer.lock.${token}.tmp`);
    await writeFile(tmpPath, JSON.stringify({ pid: process.pid, token }), { flag: "wx" });
    const corruptSeenAt = new Map<string, number>();
    const isCorruptPastGrace = (inspected: Extract<LockInspection, { state: "corrupt" }>) => {
      if (inspected.ageMs >= LOCK_CORRUPT_GRACE_MS) return true;
      const now = Date.now();
      const first = corruptSeenAt.get(inspected.signature);
      if (first === undefined) {
        corruptSeenAt.set(inspected.signature, now);
        return false;
      }
      return now - first >= LOCK_CORRUPT_GRACE_MS;
    };
    const unlinkIgnoreEnoent = (p: string) =>
      unlink(p).catch(err => {
        if ((err as NodeJS.ErrnoException).code !== "ENOENT") throw err;
      });
    const atomicRemoveStale = async (target: string) => {
      const staleTmp = `${target}.stale.${randomUUID()}.tmp`;
      try {
        await rename(target, staleTmp);
      } catch (err) {
        if ((err as NodeJS.ErrnoException).code === "ENOENT") return;
        throw err;
      }
      await unlinkIgnoreEnoent(staleTmp);
    };
    try {
      for (let attempt = 0; attempt < LOCK_MAX_ATTEMPTS; attempt++) {
        try {
          await link(tmpPath, lockPath);
          this.locked = true;
          this.lockToken = token;
          return;
        } catch (error) {
          if ((error as NodeJS.ErrnoException).code !== "EEXIST") throw error;
        }
        const inspected = await inspectLockFile(lockPath);
        if (inspected.state === "missing") continue;
        if (inspected.state === "live") {
          throw new Error(`Research cycle is already owned by process ${inspected.pid}`);
        }
        if (inspected.state === "corrupt" && !isCorruptPastGrace(inspected)) {
          await sleepMs(Math.min(Math.max(LOCK_CORRUPT_GRACE_MS - Math.max(inspected.ageMs, 0), 20), 60));
          continue;
        }
        let holdingRecover = false;
        try {
          await link(tmpPath, recoverPath);
          holdingRecover = true;
        } catch (error) {
          if ((error as NodeJS.ErrnoException).code !== "EEXIST") throw error;
          const recStatus = await inspectLockFile(recoverPath);
          if (recStatus.state === "stale" || (recStatus.state === "corrupt" && isCorruptPastGrace(recStatus))) {
            await atomicRemoveStale(recoverPath);
          } else if (recStatus.state !== "missing") {
            await sleepMs(25);
          }
          continue;
        }
        try {
          const recheck = await inspectLockFile(lockPath);
          if (recheck.state === "live") {
            throw new Error(`Research cycle is already owned by process ${recheck.pid}`);
          }
          if (recheck.state === "corrupt" && !isCorruptPastGrace(recheck)) {
            continue;
          }
          if (recheck.state === "stale" || recheck.state === "corrupt") {
            await atomicRemoveStale(lockPath);
          }
          try {
            await link(tmpPath, lockPath);
            this.locked = true;
            this.lockToken = token;
            return;
          } catch (error) {
            if ((error as NodeJS.ErrnoException).code !== "EEXIST") throw error;
          }
        } finally {
          if (holdingRecover) await unlinkIgnoreEnoent(recoverPath);
        }
      }
      throw new Error("Timed out acquiring research writer lock");
    } finally {
      await unlinkIgnoreEnoent(tmpPath);
    }
  }

  async release() {
    try { await this.writing.catch(() => {}); }
    finally {
      if (this.locked) {
        this.locked = false;
        const lockPath = join(this.directory, "writer.lock");
        const token = this.lockToken;
        this.lockToken = undefined;
        try {
          if (token) {
            const raw = await readFile(lockPath, "utf8");
            const owner = JSON.parse(raw) as { token?: unknown };
            if (owner?.token && owner.token !== token) return;
          }
          await unlink(lockPath);
        } catch (error) {
          const code = (error as NodeJS.ErrnoException).code;
          if (code !== "ENOENT" && !(error instanceof SyntaxError)) throw error;
        }
      }
    }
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
