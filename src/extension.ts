import { readdir, readFile, realpath, stat } from "node:fs/promises";
import { basename, extname, join } from "node:path";
import { isToolCallEventType, type ExtensionAPI } from "@earendil-works/pi-coding-agent";
import { Type } from "typebox";
import { Backend, domainTools } from "./backend.ts";
import { ResearchCycle } from "./research/cycle.ts";
import { CycleStore, normalizeContract, safePath } from "./research/store.ts";
import { sdkWorker } from "./research/worker.ts";

async function findDoclingPaperMd(cwd: string, stem: string, maxDepth = 3, maxDirs = 200): Promise<string | undefined> {
  if (!stem) return undefined;
  const doclingRoot = join(cwd, ".work", "docling");
  try {
    if (!(await stat(doclingRoot)).isDirectory()) return undefined;
  } catch {
    return undefined;
  }
  const targetLower = stem.toLowerCase();
  let fallback: string | undefined;
  const queue: Array<{ dir: string; depth: number }> = [{ dir: doclingRoot, depth: 0 }];
  let visited = 0;
  while (queue.length > 0 && visited < maxDirs) {
    const current = queue.shift()!;
    visited += 1;
    let entries;
    try {
      entries = await readdir(current.dir, { withFileTypes: true });
    } catch {
      continue;
    }
    for (const entry of entries) {
      if (!entry.isDirectory() || entry.isSymbolicLink()) continue;
      const entryPath = join(current.dir, entry.name);
      if (entry.name === stem || entry.name.toLowerCase() === targetLower) {
        const candidate = join(entryPath, "paper.md");
        try {
          if ((await stat(candidate)).isFile()) {
            if (entry.name === stem) return candidate;
            if (!fallback) fallback = candidate;
          }
        } catch {
        }
      }
      if (current.depth + 1 < maxDepth) queue.push({ dir: entryPath, depth: current.depth + 1 });
    }
  }
  return fallback;
}

export function registerKvasir(pi: ExtensionAPI) {
  const backend = new Backend();
  const cycle = new ResearchCycle(pi, backend, sdkWorker(backend));
  for (const tool of domainTools(backend)) pi.registerTool(tool);
  const recordFields = {
    summary: Type.String({ minLength: 1, maxLength: 500 }),
    metric: Type.Optional(Type.String({ minLength: 1, maxLength: 200 })),
    run_id: Type.Optional(Type.String({ minLength: 1, maxLength: 80 })),
    candidate_path: Type.Optional(Type.String({ minLength: 1, maxLength: 1024 })),
    git_ref: Type.Optional(Type.String({ minLength: 1, maxLength: 64 })),
  };
  const mapRecord = <T extends { summary: string; metric?: string; run_id?: string; confirmation_run_ids?: string[]; candidate_path?: string; git_ref?: string; scope?: string }>(raw?: T) =>
    raw ? { summary: raw.summary, metric: raw.metric, runId: raw.run_id, ...(raw.confirmation_run_ids ? { confirmationRunIds: raw.confirmation_run_ids } : {}), candidatePath: raw.candidate_path, gitRef: raw.git_ref, ...(raw.scope ? { scope: raw.scope } : {}) } : undefined;
  pi.registerTool({
    name: "ka_research_step", label: "Research decision", defaultActive: false,
    description: "Execute one bounded research work order in a fresh Pi session, or finish the active cycle. Available only in research mode.",
    executionMode: "sequential",
    parameters: Type.Object({
      action: Type.Union([Type.Literal("execute"), Type.Literal("finish")]),
      work_order: Type.Optional(Type.String({ minLength: 1, maxLength: 100_000 })),
      summary: Type.Optional(Type.String({ minLength: 1, maxLength: 100_000 })),
      direction: Type.Optional(Type.String({ minLength: 1, maxLength: 80 })),
      intent: Type.Optional(Type.Union([
        Type.Literal("explore_new"), Type.Literal("refine_incumbent"), Type.Literal("discriminate"),
        Type.Literal("verify_robustness"), Type.Literal("challenge_probe"),
        Type.Literal("surgical_repair"), Type.Literal("explain_fixed"),
      ])),
      decision: Type.Optional(Type.Union([
        Type.Literal("continue"), Type.Literal("supplement"), Type.Literal("pivot"),
        Type.Literal("stop_inconclusive"), Type.Literal("stop_refuted"),
      ])),
      scope_status: Type.Optional(Type.Union([
        Type.Literal("original"), Type.Literal("narrowed_diagnostic"), Type.Literal("secondary_only"),
      ])),
      prev_outcome: Type.Optional(Type.Union([
        Type.Literal("completed"), Type.Literal("established"), Type.Literal("exploratory"),
        Type.Literal("inconclusive"), Type.Literal("refuted"), Type.Literal("stalled"),
        Type.Literal("failed"), Type.Literal("partial"),
      ])),
      incumbent: Type.Optional(Type.Object({
        ...recordFields,
        confirmation_run_ids: Type.Optional(Type.Array(Type.String({ minLength: 1, maxLength: 80 }), { maxItems: 20 })),
      }, { additionalProperties: false })),
      screening_lead: Type.Optional(Type.Object(recordFields, { additionalProperties: false })),
      diagnostic_lead: Type.Optional(Type.Object({
        ...recordFields,
        scope: Type.Optional(Type.String({ minLength: 1, maxLength: 300 })),
      }, { additionalProperties: false })),
      clean_reset: Type.Optional(Type.Boolean()),
      stretch_target: Type.Optional(Type.String({ minLength: 1, maxLength: 160 })),
    }, { additionalProperties: false }),
    async execute(_id, args, signal, _update, ctx) {
      const result = await cycle.decision(
        args.action,
        args.action === "execute" ? args.work_order || "" : args.summary || "",
        ctx,
        signal,
        {
          direction: args.direction,
          intent: args.intent,
          decision: args.decision,
          scopeStatus: args.scope_status,
          prevOutcome: args.prev_outcome,
          incumbent: mapRecord(args.incumbent),
          screeningLead: mapRecord(args.screening_lead),
          diagnosticLead: mapRecord(args.diagnostic_lead),
          cleanReset: args.clean_reset,
          stretchTarget: args.stretch_target,
        },
      );
      return { content: [{ type: "text", text: JSON.stringify(result) }], details: result };
    },
  });
  pi.registerCommand("research", {
    description: "Bounded research: start [--rounds N --minutes N --launches N] GOAL | status [ID] | pause | resume ID | stop",
    handler: async (args, ctx) => {
      const [action = "status", ...parts] = args.trim().split(/\s+/);
      try {
        let result: unknown;
        if (action === "start") {
          if (!ctx.isIdle()) throw new Error("Start research when the current Pi operation is idle");
          const limits = { rounds: 4, minutes: 60, launches: 8 };
          const rawContract: Record<string, unknown> = {};
          let contractPath: string | undefined;
          let goal = parts.join(" ");
          while (goal.startsWith("--")) {
            const flag = /^--(rounds|minutes|launches|max-pivots|max-supplements|pivot-policy|contract)\s+(\S+)(?:\s+|$)/.exec(goal);
            if (!flag) throw new Error("Use valid --rounds, --minutes, --launches, --max-pivots, --max-supplements, --pivot-policy or --contract flags before the goal");
            const [, name, value] = flag;
            if (name === "rounds" || name === "minutes" || name === "launches") {
              if (!/^\d+$/.test(value)) throw new Error(`Use a positive integer for --${name}`);
              limits[name] = Number(value);
            } else if (name === "max-pivots" || name === "max-supplements") {
              if (!/^\d+$/.test(value)) throw new Error(`Use a nonnegative integer for --${name}`);
              rawContract[name === "max-pivots" ? "max_pivots" : "max_supplements_per_direction"] = Number(value);
            } else if (name === "pivot-policy") {
              rawContract.pivot_policy = value;
            } else if (name === "contract") {
              contractPath = value;
            }
            goal = goal.slice(flag[0].length);
          }
          let mergedContract: Record<string, unknown> | undefined;
          if (contractPath) {
            const target = await safePath(await realpath(ctx.cwd), contractPath);
            const loaded = JSON.parse(await readFile(target, "utf8")) as Record<string, unknown>;
            mergedContract = { ...loaded, ...rawContract };
          } else if (Object.keys(rawContract).length) {
            mergedContract = rawContract;
          }
          result = await cycle.start(ctx, goal, limits, normalizeContract(mergedContract));
        } else if (action === "resume") {
          if (!ctx.isIdle()) throw new Error("Resume research when Pi is idle");
          result = await cycle.resume(ctx, parts[0] || "");
        } else if (action === "pause") {
          result = await cycle.pause();
          if (!cycle.active) ctx.abort();
        }
        else if (action === "stop") { ctx.abort(); result = await cycle.stop(); }
        else if (action === "status") {
          if (parts[0]) {
            const saved = await CycleStore.load(ctx.cwd, parts[0]);
            result = { ...saved.state, directory: saved.directory, remaining_ms: Math.max(0, saved.state.deadline - Date.now()) };
          } else result = cycle.status();
        }
        else throw new Error("Use /research start, status, pause, resume or stop");
        const state = result as Record<string, any>;
        ctx.ui.notify(JSON.stringify({ id: state.id, status: state.status, phase: state.phase, round: state.round,
          maxRounds: state.maxRounds, launches: state.launches, maxLaunches: state.maxLaunches,
          remaining_ms: state.remaining_ms, directory: state.directory, result: state.result, error: state.error }), "info");
      } catch (error) { ctx.ui.notify(String(error), "error"); }
    },
  });
  pi.on("tool_call", async (event, ctx) => {
    if (!isToolCallEventType("read", event)) return;
    const rawPath = typeof event.input?.path === "string" ? event.input.path.trim() : "";
    if (!rawPath || !rawPath.toLowerCase().endsWith(".pdf")) return;
    const stem = basename(rawPath, extname(rawPath));
    const parsed = ctx?.cwd ? await findDoclingPaperMd(ctx.cwd, stem) : undefined;
    const reason = parsed
      ? `Blocked direct read on raw PDF (${rawPath}). Parsed Docling Markdown already exists at: ${parsed} — read that paper.md (and sibling tables/*.md, figures/*.png) instead.`
      : `Blocked direct read on raw PDF (${rawPath}) to protect context compaction. Parse it first with the Docling skill into .work/docling/${stem}/paper.md, then read the Markdown output.`;
    return { block: true, reason };
  });
  pi.on("input", event => cycle.input(event));
  pi.on("before_agent_start", (event, ctx) => cycle.beforeStart(event, ctx));
  pi.on("context", event => cycle.context(event.messages) as any);
  pi.on("turn_end", (event, ctx) => cycle.boundary(event, ctx));
  pi.on("session_before_switch", () => cycle.detach());
  pi.on("session_before_fork", () => cycle.detach());
  pi.on("session_before_tree", () => cycle.detach());
  pi.on("session_shutdown", () => cycle.shutdown());
  return cycle;
}
