import { readdir, readFile, stat } from "node:fs/promises";
import { basename, extname, join } from "node:path";
import {
  createAgentSession, createCodemodeExtension, createMcpExtension, createToolSearchExtension,
  DefaultResourceLoader, getAgentDir, isToolCallEventType, ModelRuntime, SessionManager,
} from "@earendil-works/pi-coding-agent";
import type { ExtensionContext, ExtensionFactory } from "@earendil-works/pi-coding-agent";
import alphaxivMcp from "../../mcp/alphaxiv.ts";
import huggingfaceMcp from "../../mcp/huggingface.ts";
import paperswithcodeMcp from "../../mcp/paperswithcode.ts";
import { Backend, domainTools, type RunTracker } from "../backend.ts";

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

export function createPdfReadGuardExtension(fallbackCwd?: string): ExtensionFactory {
  return pi => {
    pi.on("tool_call", async (event, ctx) => {
      if (!isToolCallEventType("read", event)) return;
      const rawPath = typeof event.input?.path === "string" ? event.input.path.trim() : "";
      if (!rawPath || !rawPath.toLowerCase().endsWith(".pdf")) return;
      const stem = basename(rawPath, extname(rawPath));
      let parsed = ctx?.cwd ? await findDoclingPaperMd(ctx.cwd, stem) : undefined;
      if (!parsed && fallbackCwd && fallbackCwd !== ctx?.cwd) {
        parsed = await findDoclingPaperMd(fallbackCwd, stem);
      }
      const reason = parsed
        ? `Blocked direct read on raw PDF (${rawPath}). Parsed Docling Markdown already exists at: ${parsed} — read that paper.md (and sibling tables/*.md, figures/*.png) instead.`
        : `Blocked direct read on raw PDF (${rawPath}) to protect context compaction. Parse it first with the Docling skill into .work/docling/${stem}/paper.md, then read the Markdown output.`;
      return { block: true, reason };
    });
  };
}

export interface WorkerResult { text: string; evidence: string; sessionFile?: string; usage: { input: number; output: number } }
export type Worker = (role: "critic" | "executor", prompt: string, options: {
  ctx: ExtensionContext; project: string; deadline: number; signal: AbortSignal;
  tracker?: RunTracker; sessionDir?: string; workDir?: string; cleanReset?: boolean;
}) => Promise<WorkerResult>;

export function sdkWorker(backend: Backend): Worker {
  return async (role, prompt, options) => {
    if (!options.ctx.model) throw new Error("Select a Pi model before starting research");
    if (options.signal.aborted) throw new Error("Research cancelled");
    const execCwd = options.workDir || options.project;
    const systemPrompt = await readFile(new URL(`../../policies/${role}.md`, import.meta.url), "utf8");
    const pdfGuard = { name: "kvasir-pdf-guard", factory: createPdfReadGuardExtension(options.project) };
    const loader = new DefaultResourceLoader({
      cwd: execCwd, agentDir: getAgentDir(), systemPrompt,
      noExtensions: true, noSkills: true, noPromptTemplates: true, noThemes: true,
      noContextFiles: role === "critic" || Boolean(options.cleanReset),
      extensionFactories: role === "executor" ? [
        pdfGuard,
        { name: "codemode", factory: createCodemodeExtension({ models: false }) },
        { name: "tool-search", factory: createToolSearchExtension() },
        { name: "mcp", factory: createMcpExtension() },
        { name: "kvasir-alphaxiv-mcp", factory: alphaxivMcp },
        { name: "kvasir-huggingface-mcp", factory: huggingfaceMcp },
        { name: "kvasir-paperswithcode-mcp", factory: paperswithcodeMcp },
      ] : [pdfGuard],
    });
    await loader.reload();
    const modelRuntime = await ModelRuntime.create({ allowModelNetwork: false });
    // ModelRegistry is the host's public facade, not a ModelRuntime instance.
    // Reuse registered provider implementations/configuration through public APIs.
    for (const id of options.ctx.modelRegistry.getRegisteredProviderIds()) {
      const config = options.ctx.modelRegistry.getRegisteredProviderConfig(id);
      const native = options.ctx.modelRegistry.getRegisteredNativeProvider(id);
      if (config) modelRuntime.registerProvider(id, config);
      if (native) modelRuntime.registerNativeProvider(native);
    }
    // Preserve a host --api-key/runtime override without writing credentials to disk.
    if (!options.ctx.modelRegistry.isUsingOAuth(options.ctx.model)) {
      const key = await options.ctx.modelRegistry.getApiKeyForProvider(options.ctx.model.provider);
      if (key) await modelRuntime.setRuntimeApiKey(options.ctx.model.provider, key, { signal: options.signal });
    }
    const executorTools = role === "executor" ? domainTools(backend, options.tracker) : [];
    const { session } = await createAgentSession({
      cwd: execCwd, model: options.ctx.model, modelRuntime,
      thinkingLevel: options.ctx.thinkingLevel, resourceLoader: loader,
      sessionManager: options.sessionDir ? SessionManager.create(execCwd, options.sessionDir) : SessionManager.inMemory(execCwd),
      tools: role === "critic" ? ["read", "grep", "find", "ls"] : [
        "read", "bash", "edit", "write", "codemode", "tool_search",
        "mcp__alphaxiv__*", "mcp__huggingface__*", "mcp__paperswithcode__*",
        ...executorTools.map(tool => tool.name),
      ],
      customTools: executorTools,
    });
    let evidence = "";
    const calls = new Map<string, string>();
    const unsubscribe = session.subscribe(event => {
      if (event.type === "tool_execution_start" && event.toolName === "read") calls.set(event.toolCallId, JSON.stringify(event.args));
      if (event.type === "tool_execution_end" && calls.has(event.toolCallId) && !event.isError && evidence.length < 16_000) {
        const content = event.result.content as Array<{ type: string; text?: string }>;
        const text = content.filter(item => item.type === "text").map(item => item.text || "").join("\n");
        evidence += `\n### Original read ${calls.get(event.toolCallId)}\n${text.slice(0, 4000)}\n`;
      }
    });
    let interrupted = false;
    const abort = () => { interrupted = true; void session.abort(); };
    const timeout = setTimeout(abort, Math.max(1, Math.min(options.deadline - Date.now(), role === "critic" ? 120_000 : 2_147_483_647)));
    options.signal.addEventListener("abort", abort, { once: true });
    try {
      if (options.signal.aborted) throw new Error("Research cancelled");
      await session.bindExtensions({});
      await session.prompt(prompt);
      if (options.signal.aborted || interrupted) throw new Error("Research cancelled or timed out");
      const last = session.messages.findLast(message => message.role === "assistant");
      if (last?.role === "assistant" && ["error", "aborted"].includes(last.stopReason)) {
        throw new Error(last.errorMessage || `${role} response ${last.stopReason}`);
      }
      const text = session.getLastAssistantText() || "";
      if (!text.trim()) throw new Error(`${role} did not return a completed text result`);
      const usage = { input: 0, output: 0 };
      for (const message of session.messages) if (message.role === "assistant") {
        usage.input += message.usage.input; usage.output += message.usage.output;
      }
      return { text, evidence, sessionFile: session.sessionFile, usage };
    } catch (error) {
      throw Object.assign(error instanceof Error ? error : new Error(String(error)), { partialText: session.getLastAssistantText() || "" });
    } finally {
      clearTimeout(timeout); options.signal.removeEventListener("abort", abort); unsubscribe();
      try { await session.extensionRunner.emit({ type: "session_shutdown", reason: "quit" }); }
      finally { session.dispose(); }
    }
  };
}
