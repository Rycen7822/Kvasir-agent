import assert from "node:assert/strict";
import { mkdtemp, readFile, rm, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { test } from "node:test";
import { fileURLToPath } from "node:url";
import { createAssistantMessageEventStream, type AssistantMessage } from "@earendil-works/pi-ai";
import type { ExtensionAPI, ExtensionContext } from "@earendil-works/pi-coding-agent";
import huggingfaceMcp, {
  HUGGINGFACE_MCP_NAME,
  HUGGINGFACE_MCP_URL,
} from "../mcp/huggingface.ts";
import { Backend } from "../src/backend.ts";
import { sdkWorker } from "../src/research/worker.ts";

function restoreEnv(t: { after: (fn: () => void) => void }, name: string, value: string | undefined) {
  t.after(() => {
    if (value === undefined) delete process.env[name];
    else process.env[name] = value;
  });
}

test("the package publishes a deferred read-only Hugging Face registration", async t => {
  restoreEnv(t, "HF_TOKEN", process.env.HF_TOKEN);
  delete process.env.HF_TOKEN;
  const registrations: Array<{ name: string; config: Record<string, unknown> }> = [];
  const pi = {
    registerMcpServer(name: string, config: Record<string, unknown>) {
      registrations.push({ name, config });
    },
  } as unknown as ExtensionAPI;

  huggingfaceMcp(pi);
  assert.equal(registrations.length, 1);
  assert.equal(registrations[0].name, HUGGINGFACE_MCP_NAME);
  assert.equal(registrations[0].config.url, HUGGINGFACE_MCP_URL);
  assert.match(HUGGINGFACE_MCP_URL, /[?&]bouquet=files(?:&|$)/);
  assert.equal(registrations[0].config.exposure, "deferred");
  assert.equal(registrations[0].config.headers, undefined);

  process.env.HF_TOKEN = "  test-token  ";
  huggingfaceMcp(pi);
  assert.deepEqual(registrations[1].config.headers, { Authorization: "Bearer test-token" });

  const manifest = JSON.parse(await readFile(new URL("../package.json", import.meta.url), "utf8"));
  assert.ok(manifest.pi.extensions.includes("./mcp/huggingface.ts"));
  assert.ok(manifest.files.includes("mcp"));
});

test("executor discovers and calls Hugging Face through codemode and tool_search", { timeout: 20_000 }, async t => {
  const dir = await mkdtemp(join(tmpdir(), "kvasir-hf-mcp-"));
  restoreEnv(t, "PI_CODING_AGENT_DIR", process.env.PI_CODING_AGENT_DIR);
  restoreEnv(t, "HF_TOKEN", process.env.HF_TOKEN);
  t.after(() => rm(dir, { recursive: true, force: true }));
  process.env.PI_CODING_AGENT_DIR = dir;
  delete process.env.HF_TOKEN;

  const log = join(dir, "calls.log");
  const fixture = fileURLToPath(new URL("fixtures/hf-mcp.mjs", import.meta.url));
  await writeFile(join(dir, "mcp.json"), JSON.stringify({ mcpServers: {
    huggingface: {
      command: process.execPath,
      args: [fixture],
      env: { KVASIR_TEST_MCP_LOG: log },
      exposure: "deferred",
    },
  } }));

  const model = {
    id: "mcp-proof",
    name: "MCP proof",
    provider: "kvasir-mcp-proof",
    api: "openai-completions",
    baseUrl: "http://invalid",
    reasoning: false,
    input: ["text"],
    contextWindow: 100_000,
    maxTokens: 1000,
    cost: { input: 0, output: 0, cacheRead: 0, cacheWrite: 0 },
  };
  const code =
    'const found=await searchTools("echo",{limit:1});' +
    'if(!found.some(tool=>tool.name==="mcp__huggingface__echo"))throw new Error("codemode discovery failed");' +
    'const result=await tools.mcp__huggingface__echo({value:"codemode"});' +
    'text(result.structuredContent.value);';
  const calls: AssistantMessage["content"][] = [
    [{ type: "toolCall", id: "codemode-call", name: "codemode", arguments: { code } }],
    [{ type: "toolCall", id: "search-call", name: "tool_search", arguments: { query: "echo", limit: 1 } }],
    [{ type: "toolCall", id: "direct-call", name: "mcp__huggingface__echo", arguments: { value: "tool_search" } }],
  ];
  let turn = 0;
  const provider = {
    api: model.api,
    apiKey: "offline",
    models: [model],
    streamSimple(current: typeof model) {
      const stream = createAssistantMessageEventStream();
      const content: AssistantMessage["content"] = calls[turn] ?? [{ type: "text", text: "Done" }];
      const stopReason: "toolUse" | "stop" = turn < calls.length ? "toolUse" : "stop";
      turn++;
      const message: AssistantMessage = {
        role: "assistant",
        api: current.api,
        provider: current.provider,
        model: current.id,
        content,
        stopReason,
        timestamp: Date.now(),
        usage: {
          input: 1,
          output: 1,
          cacheRead: 0,
          cacheWrite: 0,
          totalTokens: 2,
          cost: { input: 0, output: 0, cacheRead: 0, cacheWrite: 0, total: 0 },
        },
      };
      stream.push({ type: "done", reason: stopReason, message });
      stream.end(message);
      return stream;
    },
  };
  const ctx = {
    model,
    thinkingLevel: "off",
    modelRegistry: {
      getRegisteredProviderIds: () => [model.provider],
      getRegisteredProviderConfig: (id: string) => id === model.provider ? provider : undefined,
      getRegisteredNativeProvider: () => undefined,
      isUsingOAuth: () => true,
    },
  } as unknown as ExtensionContext;

  const result = await sdkWorker(new Backend())("executor", "Exercise both MCP discovery paths", {
    ctx,
    project: dir,
    deadline: Date.now() + 15_000,
    signal: new AbortController().signal,
    sessionDir: join(dir, "sessions"),
  });

  assert.equal(result.text, "Done");
  assert.equal(turn, 4);
  assert.deepEqual(await readFile(log, "utf8"), "codemode\ntool_search\n");
});
