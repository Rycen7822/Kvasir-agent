import { readFile, access } from "node:fs/promises";
import { join } from "node:path";
import type { ExtensionAPI, ExtensionCommandContext, ExtensionContext, TurnEndEvent, BoundaryResult } from "@earendil-works/pi-coding-agent";
import { Backend, type Payload, type RunTracker } from "../backend.ts";
import { CycleStore } from "./store.ts";
import type { Worker } from "./worker.ts";

const MARKER = "kvasir-research-start";
const TERMINAL = new Set(["completed", "failed", "timed_out", "cancelled", "interrupted"]);
export interface Limits { rounds: number; minutes: number; launches: number }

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

  private pi: ExtensionAPI;
  private backend: Backend;
  private worker: Worker;
  constructor(pi: ExtensionAPI, backend: Backend, worker: Worker) { this.pi = pi; this.backend = backend; this.worker = worker; }
  get active() { return this.store?.state.status === "active"; }

  private activate() {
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
      this.cancellation.abort(); ctx.abort();
      this.closing = this.limit().then(() => this.stopRuns(store)).catch(async error => {
        store.state.error = `Time limit reached; cleanup requires attention: ${String(error)}`;
        await store.save().catch(() => {});
      }).finally(() => { this.closing = undefined; });
    }, Math.max(1, Math.min(remaining, 2_147_483_647)));
    this.deadlineTimer.unref();
  }
  private marker() { return { customType: MARKER, content: "Continue the bounded Kvasir research cycle.", display: false }; }
  private signal(ctx: ExtensionContext) {
    return ctx.signal ? AbortSignal.any([ctx.signal, this.cancellation.signal]) : this.cancellation.signal;
  }

  async start(ctx: ExtensionCommandContext, goal: string, limits: Limits) {
    if (this.active || this.busy || this.preparing || this.closing) throw new Error("Pause or stop the current research cycle and let cleanup finish first");
    if (!goal.trim()) throw new Error("Provide a research goal");
    for (const value of Object.values(limits)) if (!Number.isSafeInteger(value) || value <= 0) throw new Error("Research limits must be positive integers");
    const ready = await this.backend.call("ka_research_status", { project: ctx.cwd });
    if (!ready.ok) throw new Error("Initialize this project manually before starting a research cycle");
    await this.store?.release();
    this.store = await CycleStore.create(ctx.cwd, goal, limits, this.pi.getActiveTools());
    this.store.state.sessionFile = ctx.sessionManager.getSessionFile();
    this.cancellation = new AbortController(); this.armDeadline(ctx); this.activate();
    await this.prepare(ctx);
    if (this.active) { this.bootstrap = true; this.pi.sendMessage(this.marker(), { triggerTurn: true }); }
    return this.status();
  }

  async resume(ctx: ExtensionCommandContext, id: string) {
    if (this.active || this.busy || this.preparing || this.closing) throw new Error("A research cycle or its cleanup is already active");
    const ready = await this.backend.call("ka_research_status", { project: ctx.cwd });
    if (!ready.ok) throw new Error("Initialize this project manually before resuming research");
    await this.store?.release();
    const store = await CycleStore.load(ctx.cwd, id);
    if (["completed", "stopped", "limited"].includes(store.state.status)) throw new Error("This research cycle has ended; start a new bounded cycle");
    await store.acquire(); this.store = store;
    this.store.state.previousTools = this.pi.getActiveTools();
    this.store.state.status = "active"; this.store.state.pauseRequested = false;
    this.cancellation = new AbortController();
    this.armDeadline(ctx);
    try {
      const receipts = await this.receipts();
      await store.file("recovery.md", JSON.stringify(receipts, null, 2));
    } catch (error) { await this.interrupt(error); throw error; }
    if (store.state.phase === "executing") {
      store.state.error = "Prior executor interrupted; inspect saved handover/session and existing runs before another investigation.";
      store.state.phase = "ready";
    }
    await store.save(); this.activate(); await this.prepare(ctx);
    if (this.active) { this.bootstrap = true; this.pi.sendMessage(this.marker(), { triggerTurn: true }); }
    return this.status();
  }

  status() {
    const store = this.store;
    return store ? { ...store.state, directory: store.directory, remaining_ms: Math.max(0, store.state.deadline - Date.now()) }
      : { status: "idle" };
  }

  async pause() {
    if (!this.store || !this.active) return this.status();
    this.store.state.pauseRequested = true;
    if (!this.busy && this.store.state.phase !== "executing") {
      this.store.state.status = "paused"; this.cancellation.abort(); this.restore();
    }
    await this.store.save(); return this.status();
  }

  async stop() {
    if (!this.store) return this.status();
    if (["completed", "limited", "stopped"].includes(this.store.state.status)) {
      await this.closing; await this.stopRuns(); return this.status();
    }
    this.store.state.status = "stopped"; this.cancellation.abort();
    try { await this.store.save(); await this.stopRuns(); } finally { this.restore(); }
    return this.status();
  }

  async shutdown() {
    if (!this.store) return;
    try {
      this.cancellation.abort();
      if (this.active) {
        this.store.state.status = "interrupted"; await this.store.save();
      }
      await this.investigation;
      await this.preparing?.catch(() => {});
      await this.closing;
      await this.stopRuns();
    } finally { this.restore(); await this.store.release(); }
  }

  async detach() {
    await this.shutdown();
    this.store = undefined; this.bootstrap = false; this.observation = "";
  }

  private async interrupt(error: unknown) {
    if (!this.store) return;
    if (this.active) this.store.state.status = "interrupted";
    this.store.state.error = String(error).slice(0, 2000);
    this.cancellation.abort();
    try { await this.store.save(); } finally { this.restore(); }
  }

  async input(event: { source: string; text: string }) {
    if (!this.active || event.source === "extension") return;
    try {
      this.store!.state.goal += `\n\n## User update\n${event.text}`;
      await this.store!.file("task.md", this.store!.state.goal); await this.store!.save();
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
      await this.store.save(); this.restore();
    }
    if (this.bootstrap) {
      this.bootstrap = false;
      return { entries: [{ type: "compaction", summary: this.observation, firstKeptEntryId: event.messageEntryId }] };
    }
  }

  async decision(action: "execute" | "finish", text: string, ctx: ExtensionContext, signal?: AbortSignal) {
    const store = this.store;
    if (!store || !this.active || store.state.phase !== "deciding" || this.busy) throw new Error("No research decision is currently open");
    if (!text.trim()) throw new Error("Provide a complete work order or final summary");
    if (action === "finish") {
      try {
        if (store.state.requests.length) await this.stopRuns();
        const receipts = store.state.requests.length ? await this.receipts() : [];
        const report = await store.file("report.md", text + (receipts.length ? `\n\n## Actual run receipts at finish\n\n${JSON.stringify(receipts, null, 2)}\n` : ""));
        if (!this.active) return { ok: true, status: store.state.status, report_path: report };
        store.state.status = "completed"; await store.save(); this.restore();
        return { ok: true, status: "completed", report_path: report };
      } catch (error) { await this.interrupt(error); throw error; }
    }
    if (store.exhausted()) { await this.limit(); throw new Error("Research budget exhausted"); }
    this.busy = true;
    let finished!: () => void;
    this.investigation = new Promise<void>(resolve => { finished = resolve; });
    store.state.round += 1; store.state.phase = "executing";
    const operationSignal = AbortSignal.any([this.signal(ctx), ...(signal ? [signal] : [])]);
    let result = "", outcome = "completed";
    try {
      const workOrder = await store.file(store.roundPath("work-order.md"), text);
      await store.save();
      const worker = await this.worker("executor", [
        `Project: ${store.state.project}`, `Cycle: ${store.state.id}; round: ${store.state.round}`,
        `Request keys MUST begin with ${store.state.id}-`,
        `Goal and hard constraints:\n${store.state.goal}`,
        `Output directory: ${join(store.directory, store.roundPath("."))}`,
        `Main artifact: ${join(store.directory, store.roundPath("artifact.md"))}`,
        `Work order file: ${workOrder}\n\n${text}`,
      ].join("\n\n"), { ctx, project: store.state.project, deadline: store.state.deadline,
        signal: operationSignal, tracker: this.tracker(), sessionDir: join(store.directory, store.roundPath("session")) });
      result = worker.text + `\n\nPi session: ${worker.sessionFile || "in-memory"}\nReported model usage: ${JSON.stringify(worker.usage)}\n`;
      await this.waitRuns(operationSignal);
    } catch (error) {
      outcome = "partial";
      result = `Investigation incomplete: ${String(error)}\n\n${(error as any).partialText || ""}`;
      if (operationSignal.aborted && this.active) store.state.status = "interrupted";
      try { await this.stopRuns(); } catch (cleanup) { result += `\nCleanup still requires attention: ${String(cleanup)}\n`; }
    } finally {
      try {
      const receipts = await this.receipts().catch(error => [{ error: String(error) }]);
      const artifact = join(store.directory, store.roundPath("artifact.md"));
      const hasArtifact = await access(artifact).then(() => true, () => false);
      store.state.result = await store.file(store.roundPath("result.md"), result +
        `\n\nPrimary artifact: ${hasArtifact ? artifact : "Unavailable; complete reply retained above."}\n` +
        `\n\n## Actual run receipts\n\n${JSON.stringify(receipts, null, 2)}\n`);
      store.state.phase = "ready"; await store.save();
      } catch (error) { await this.interrupt(error); throw error; }
      finally { this.busy = false; finished(); this.investigation = undefined; if (!this.active) this.restore(); }
    }
    return { ok: true, outcome, result_path: store.state.result, cycle_id: store.state.id, round: store.state.round };
  }

  private tracker(): RunTracker {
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
        if (!existing) { store.state.launches += 1; store.state.requests.push({ key: args.idempotency_key }); }
        await store.save();
      },
      after: async (args, result) => {
        const request = this.store!.state.requests.find(item => item.key === args.idempotency_key)!;
        if (result.run_id) request.runId = result.run_id;
        await this.store!.save();
        if (!this.active && request.runId) await this.backend.call("ka_experiment", { project: this.store!.state.project, action: "stop", run_id: request.runId });
      },
    };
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

  private async limit() {
    this.store!.state.status = "limited";
    await this.store!.file("report.md", `Research budget exhausted.\n\nLast result: ${this.store!.state.result || join(this.store!.directory, this.store!.roundPath("result.md"))}\nAn interrupted investigation may still be saving its partial handover.\n`);
    await this.store!.save(); this.restore();
  }

  private async prepare(ctx: ExtensionContext) {
    if (this.preparing) return this.preparing;
    this.preparing = this.prepareObservation(ctx).catch(async error => { await this.interrupt(error); throw error; })
      .finally(() => { this.preparing = undefined; });
    return this.preparing;
  }

  private async prepareObservation(ctx: ExtensionContext) {
    const store = this.store!;
    if (!this.active) return;
    if (store.state.pauseRequested) { store.state.status = "paused"; await store.save(); this.restore(); return; }
    if (store.exhausted()) { await this.limit(); return; }
    store.state.phase = "preparing"; await store.save();
    const receipts = await this.receipts();
    const previous = store.state.result ? await readFile(store.state.result, "utf8") : "No prior investigation.";
    const selectionGoal = store.state.goal;
    const facts = (runs: Payload[]) => `Goal and user constraints:\n${store.state.goal}\n\nProject: ${store.state.project}\nCycle directory: ${store.directory}\nRound completed: ${store.state.round}/${store.state.maxRounds}\nRemaining milliseconds: ${Math.max(0, store.state.deadline - Date.now())}\nLaunch requests: ${store.state.launches}/${store.state.maxLaunches}\nRecovery note: ${store.state.error || "none"}\nPrevious result path: ${store.state.result || "none"}\n\nActual experiment receipts:\n${JSON.stringify(runs)}\n\nPrevious handover (read the full file if shortened):\n${previous.slice(0, 24_000)}`;
    let assessment = "Critic unavailable; decide from actual files and results.", evidence = "";
    try {
      const result = await this.worker("critic", facts(receipts), { ctx, project: store.state.project, deadline: store.state.deadline, signal: this.signal(ctx) });
      assessment = result.text; evidence = result.evidence;
    } catch (error) { assessment += `\n${String(error)}`; }
    if (!this.active || this.signal(ctx).aborted) {
      if (this.active) { store.state.status = "interrupted"; await store.save(); this.restore(); }
      return;
    }
    if (store.exhausted()) { await this.limit(); return; }
    if (store.state.goal !== selectionGoal) assessment += "\n\nUser instructions changed during selection; follow the latest goal above.";
    const currentReceipts = receipts.some(receipt => !TERMINAL.has(receipt.status)) ? await this.receipts() : receipts;
    const next = `rounds/${String(store.state.round + 1).padStart(4, "0")}`;
    const assessmentPath = await store.file(`${next}/assessment.md`, assessment + "\n\n## Original evidence\n" + evidence);
    const policy = await readFile(new URL("../../policies/actor.md", import.meta.url), "utf8");
    this.observation = `${policy}\n\n${facts(currentReceipts)}\n\n## Advisory critique\n${assessment}\nCritique file: ${assessmentPath}\n\n## Original selected evidence\n${evidence}\n`;
    store.state.observation = await store.file(`${next}/observation.md`, this.observation);
    store.state.phase = "deciding"; await store.save(); this.activate();
  }
}
