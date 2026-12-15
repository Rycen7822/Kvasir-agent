import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";
import { Type } from "typebox";
import { Backend, domainTools } from "./backend.ts";
import { ResearchCycle } from "./research/cycle.ts";
import { CycleStore } from "./research/store.ts";
import { sdkWorker } from "./research/worker.ts";

export function registerKvasir(pi: ExtensionAPI) {
  const backend = new Backend();
  const cycle = new ResearchCycle(pi, backend, sdkWorker(backend));
  for (const tool of domainTools(backend)) pi.registerTool(tool);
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
        Type.Literal("verify_robustness"), Type.Literal("surgical_repair"), Type.Literal("explain_fixed"),
      ])),
      incumbent: Type.Optional(Type.Object({
        summary: Type.String({ minLength: 1, maxLength: 500 }),
        metric: Type.Optional(Type.String({ minLength: 1, maxLength: 200 })),
        run_id: Type.Optional(Type.String({ minLength: 1, maxLength: 80 })),
        candidate_path: Type.Optional(Type.String({ minLength: 1, maxLength: 1024 })),
        git_ref: Type.Optional(Type.String({ minLength: 1, maxLength: 64 })),
      }, { additionalProperties: false })),
    }, { additionalProperties: false }),
    async execute(_id, args, signal, _update, ctx) {
      const incumbent = args.incumbent ? {
        summary: args.incumbent.summary,
        metric: args.incumbent.metric,
        runId: args.incumbent.run_id,
        candidatePath: args.incumbent.candidate_path,
        gitRef: args.incumbent.git_ref,
      } : undefined;
      const result = await cycle.decision(
        args.action,
        args.action === "execute" ? args.work_order || "" : args.summary || "",
        ctx,
        signal,
        { direction: args.direction, intent: args.intent, incumbent },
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
          let goal = parts.join(" ");
          while (goal.startsWith("--")) {
            const flag = /^--(rounds|minutes|launches)\s+(\d+)(?:\s+|$)/.exec(goal);
            if (!flag) throw new Error("Use positive --rounds, --minutes and --launches before the goal");
            limits[flag[1] as keyof typeof limits] = Number(flag[2]); goal = goal.slice(flag[0].length);
          }
          result = await cycle.start(ctx, goal, limits);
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
