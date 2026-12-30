import { spawn } from "node:child_process";
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import type { ToolDefinition } from "@earendil-works/pi-coding-agent";
import type { TSchema } from "typebox";

export const PACKAGE_ROOT = fileURLToPath(new URL("../", import.meta.url));
export type Payload = Record<string, any>;
export const definitions: Array<{ name: string; description: string; inputSchema: TSchema; annotations?: any }> =
  JSON.parse(readFileSync(new URL("../resources/tools.json", import.meta.url), "utf8"));

export class Backend {
  readonly python: string;
  constructor(python = process.env.KVASIR_PYTHON || "python3") { this.python = python; }

  request(request: Payload, signal?: AbortSignal): Promise<Payload> {
    return new Promise((resolve, reject) => {
      const child = spawn(this.python, [fileURLToPath(new URL("../scripts/ka_backend.py", import.meta.url))], {
        cwd: PACKAGE_ROOT, stdio: ["pipe", "pipe", "pipe"],
        env: { ...process.env, PYTHONDONTWRITEBYTECODE: "1" },
      });
      let stdout = "", stderr = "", failure: Error | undefined;
      const abort = () => { failure = new Error("Kvasir request cancelled"); child.kill("SIGTERM"); };
      const timer = setTimeout(() => { failure = new Error("Kvasir backend timed out"); child.kill("SIGKILL"); }, 60_000);
      signal?.addEventListener("abort", abort, { once: true });
      if (signal?.aborted) abort();
      child.stdout.setEncoding("utf8");
      child.stderr.setEncoding("utf8");
      child.stdout.on("data", chunk => {
        stdout += chunk;
        if (stdout.length > 2_000_000) { failure = new Error("Backend response exceeds limit"); child.kill("SIGKILL"); }
      });
      child.stderr.on("data", chunk => { stderr = (stderr + chunk).slice(-4000); });
      child.stdin.on("error", () => {});
      child.on("error", error => { failure = error; });
      child.on("close", () => {
        clearTimeout(timer); signal?.removeEventListener("abort", abort);
        if (failure) return reject(failure);
        try { resolve(JSON.parse(stdout)); }
        catch { reject(new Error(`Kvasir backend did not return JSON: ${stderr.slice(0, 300)}`)); }
      });
      child.stdin.end(JSON.stringify(request));
    });
  }

  call(name: string, args: Payload, signal?: AbortSignal) { return this.request({ name, args }, signal); }
  lookup(project: string, key: string) { return this.request({ operation: "lookup_run", project, idempotency_key: key }); }
}

export interface RunTracker {
  before(args: Payload): Promise<void>;
  after(args: Payload, result: Payload): Promise<void>;
}

export function domainTools(backend: Backend, tracker?: RunTracker): ToolDefinition[] {
  return definitions.map(definition => ({
    name: definition.name, label: definition.name, description: definition.description,
    parameters: definition.inputSchema, annotations: definition.annotations,
    executionMode: "sequential" as const,
    async execute(_id, args, signal) {
      const input = args as Payload;
      const launch = definition.name === "ka_experiment" && input.action === "run";
      if (launch) await tracker?.before(input);
      if (signal?.aborted) throw new Error("Kvasir request cancelled before dispatch");
      // A launch must return its identity even when the model is cancelled halfway through.
      const result = await backend.call(definition.name, input, launch ? undefined : signal);
      if (launch) {
        await tracker?.after(input, result);
        if (signal?.aborted && result.run_id) await backend.call("ka_experiment", {
          project: input.project, action: "stop", run_id: result.run_id,
        });
      }
      if (!result.ok) throw new Error(JSON.stringify(result));
      return { content: [{ type: "text" as const, text: JSON.stringify(result) }], details: result };
    },
  }));
}
