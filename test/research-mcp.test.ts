import assert from "node:assert/strict";
import { mkdtemp, readFile, rm, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { test } from "node:test";
import { fileURLToPath } from "node:url";
import { createAssistantMessageEventStream, type AssistantMessage } from "@earendil-works/pi-ai";
import type { ExtensionAPI, ExtensionContext } from "@earendil-works/pi-coding-agent";
import alphaxivMcp, {
  ALPHAXIV_MCP_NAME,
  ALPHAXIV_MCP_URL,
  ALPHAXIV_HIDDEN_TOOLS,
} from "../mcp/alphaxiv.ts";
import huggingfaceMcp, {
  HUGGINGFACE_MCP_NAME,
  HUGGINGFACE_MCP_URL,
} from "../mcp/huggingface.ts";
import paperswithcodeMcp, {
  PAPERSWITHCODE_MCP_NAME,
  PAPERSWITHCODE_MCP_URL,
} from "../mcp/paperswithcode.ts";
import { Backend } from "../src/backend.ts";
import { sdkWorker } from "../src/research/worker.ts";

function restoreEnv(t: { after: (fn: () => void) => void }, name: string, value: string | undefined) {
  t.after(() => {
    if (value === undefined) delete process.env[name];
    else process.env[name] = value;
  });
}

test("the package publishes deferred read-only research MCP registrations", async t => {
  const dir = await mkdtemp(join(tmpdir(), "kvasir-mcp-registration-"));
  restoreEnv(t, "PI_CODING_AGENT_DIR", process.env.PI_CODING_AGENT_DIR);
  t.after(() => rm(dir, { recursive: true, force: true }));
  process.env.PI_CODING_AGENT_DIR = dir;
  restoreEnv(t, "HF_TOKEN", process.env.HF_TOKEN);
  restoreEnv(t, "ALPHAXIV_API_KEY", process.env.ALPHAXIV_API_KEY);
  delete process.env.HF_TOKEN;
  delete process.env.ALPHAXIV_API_KEY;
  const registrations: Array<{ name: string; config: Record<string, unknown> }> = [];
  const pi = {
    registerMcpServer(name: string, config: Record<string, unknown>) {
      registrations.push({ name, config });
    },
  } as unknown as ExtensionAPI;
  const latest = () => registrations.at(-1)!.config;
  const storeAlphaKey = (key: string) => writeFile(join(dir, "auth.json"), JSON.stringify({
    alphaxiv: { type: "api_key", key },
  }));

  huggingfaceMcp(pi);
  paperswithcodeMcp(pi);
  alphaxivMcp(pi);
  assert.equal(registrations.length, 3);
  const byName = new Map(registrations.map(registration => [registration.name, registration.config]));
  assert.equal(byName.get(HUGGINGFACE_MCP_NAME)?.url, HUGGINGFACE_MCP_URL);
  assert.match(HUGGINGFACE_MCP_URL, /[?&]bouquet=files(?:&|$)/);
  assert.equal(byName.get(HUGGINGFACE_MCP_NAME)?.exposure, "deferred");
  assert.equal(byName.get(HUGGINGFACE_MCP_NAME)?.headers, undefined);
  assert.equal(byName.get(PAPERSWITHCODE_MCP_NAME)?.url, PAPERSWITHCODE_MCP_URL);
  assert.equal(byName.get(PAPERSWITHCODE_MCP_NAME)?.exposure, "deferred");
  assert.equal(byName.get(PAPERSWITHCODE_MCP_NAME)?.headers, undefined);
  assert.equal(byName.get(ALPHAXIV_MCP_NAME)?.url, ALPHAXIV_MCP_URL);
  assert.equal(byName.get(ALPHAXIV_MCP_NAME)?.exposure, "deferred");
  assert.equal(byName.get(ALPHAXIV_MCP_NAME)?.headers, undefined);
  const alphaExposure = byName.get(ALPHAXIV_MCP_NAME)?.toolExposure as Record<string, string>;
  for (const tool of ALPHAXIV_HIDDEN_TOOLS) assert.equal(alphaExposure[tool], "hidden");

  await storeAlphaKey("  stored-alpha-key  ");
  alphaxivMcp(pi);
  assert.deepEqual(latest().headers, { Authorization: "Bearer stored-alpha-key" });

  process.env.HF_TOKEN = "  test-token  ";
  huggingfaceMcp(pi);
  assert.deepEqual(latest().headers, { Authorization: "Bearer test-token" });
  process.env.ALPHAXIV_API_KEY = "  alpha-key  ";
  alphaxivMcp(pi);
  assert.deepEqual(latest().headers, { Authorization: "Bearer alpha-key" });

  delete process.env.ALPHAXIV_API_KEY;
  await storeAlphaKey("!printf should-not-be-sent");
  alphaxivMcp(pi);
  assert.equal(latest().headers, undefined);

  const manifest = JSON.parse(await readFile(new URL("../package.json", import.meta.url), "utf8"));
  assert.ok(manifest.pi.extensions.includes("./mcp/huggingface.ts"));
  assert.ok(manifest.pi.extensions.includes("./mcp/paperswithcode.ts"));
  assert.ok(manifest.pi.extensions.includes("./mcp/alphaxiv.ts"));
  assert.ok(manifest.files.includes("mcp"));
});

test("executor discovers and calls research MCP servers through codemode and tool_search", { timeout: 20_000 }, async t => {
  const dir = await mkdtemp(join(tmpdir(), "kvasir-research-mcp-"));
  restoreEnv(t, "PI_CODING_AGENT_DIR", process.env.PI_CODING_AGENT_DIR);
  restoreEnv(t, "HF_TOKEN", process.env.HF_TOKEN);
  restoreEnv(t, "ALPHAXIV_API_KEY", process.env.ALPHAXIV_API_KEY);
  t.after(() => rm(dir, { recursive: true, force: true }));
  process.env.PI_CODING_AGENT_DIR = dir;
  delete process.env.HF_TOKEN;
  delete process.env.ALPHAXIV_API_KEY;

  const log = join(dir, "calls.log");
  const fixture = fileURLToPath(new URL("fixtures/research-mcp.mjs", import.meta.url));
  const server = {
    command: process.execPath,
    args: [fixture],
    env: { KVASIR_TEST_MCP_LOG: log },
    exposure: "deferred",
  };
  const serverNames = [ALPHAXIV_MCP_NAME, HUGGINGFACE_MCP_NAME, PAPERSWITHCODE_MCP_NAME];
  await writeFile(join(dir, "mcp.json"), JSON.stringify({
    mcpServers: Object.fromEntries(serverNames.map(name => [name, server])),
  }));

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
    `const servers=${JSON.stringify(serverNames)};` +
    'const found=await searchTools("echo",{limit:servers.length});' +
    'for(const server of servers){const name=`mcp__${server}__echo`;' +
    'if(!found.some(tool=>tool.name===name))throw new Error("codemode discovery failed: "+name);' +
    'const result=await tools[name]({value:`${server}-codemode`});' +
    'text(result.structuredContent.value);}';
  const calls: AssistantMessage["content"][] = [
    [{ type: "toolCall", id: "codemode-call", name: "codemode", arguments: { code } }],
    [{ type: "toolCall", id: "search-call", name: "tool_search", arguments: { query: "echo", limit: serverNames.length } }],
    serverNames.map(name => ({
      type: "toolCall" as const,
      id: `${name}-direct`,
      name: `mcp__${name}__echo`,
      arguments: { value: `${name}-tool-search` },
    })),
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
  const observed = (await readFile(log, "utf8")).trim().split("\n").sort();
  const expected = serverNames.flatMap(name => [`${name}-codemode`, `${name}-tool-search`]).sort();
  assert.deepEqual(observed, expected);
});

test("sdkWorker enforces raw-PDF read guard for both critic and executor sessions", { timeout: 20_000 }, async t => {
  const dir = await mkdtemp(join(tmpdir(), "kvasir-worker-pdf-"));
  const workDir = join(dir, "clean-work");
  restoreEnv(t, "PI_CODING_AGENT_DIR", process.env.PI_CODING_AGENT_DIR);
  t.after(() => rm(dir, { recursive: true, force: true }));
  process.env.PI_CODING_AGENT_DIR = dir;

  const { mkdir } = await import("node:fs/promises");
  await mkdir(join(dir, ".work", "docling", "SamplePaper"), { recursive: true });
  await mkdir(workDir, { recursive: true });
  const parsedMd = join(dir, ".work", "docling", "SamplePaper", "paper.md");
  await writeFile(parsedMd, "# Parsed SamplePaper\n");
  await writeFile(join(dir, "SamplePaper.pdf"), "%PDF-1.4\nRAW_BINARY_SECRET\n");
  await writeFile(join(workDir, "SamplePaper.pdf"), "%PDF-1.4\nRAW_BINARY_SECRET\n");

  for (const role of ["critic", "executor"] as const) {
    const model = {
      id: `pdf-guard-${role}`,
      name: `PDF guard ${role}`,
      provider: `kvasir-pdf-guard-${role}`,
      api: "openai-completions",
      baseUrl: "http://invalid",
      reasoning: false,
      input: ["text"],
      contextWindow: 100_000,
      maxTokens: 1000,
      cost: { input: 0, output: 0, cacheRead: 0, cacheWrite: 0 },
    };
    let turn = 0;
    const seenToolResults: string[] = [];
    const provider = {
      api: model.api,
      apiKey: "offline",
      models: [model],
      streamSimple(current: typeof model, context: { messages: Array<Record<string, any>> }) {
        for (const msg of context.messages) {
          if (msg.role === "toolResult") {
            const txt = Array.isArray(msg.content) ? msg.content.map((c: any) => c.text || "").join("\n") : "";
            seenToolResults.push(txt);
          }
        }
        const stream = createAssistantMessageEventStream();
        const content: AssistantMessage["content"] = turn === 0
          ? [{ type: "toolCall", id: `read-pdf-${role}`, name: "read", arguments: { path: "SamplePaper.pdf" } }]
          : [{ type: "text", text: `Blocked as expected for ${role}` }];
        const stopReason: "toolUse" | "stop" = turn === 0 ? "toolUse" : "stop";
        turn++;
        const message: AssistantMessage = {
          role: "assistant",
          api: current.api,
          provider: current.provider,
          model: current.id,
          content,
          stopReason,
          timestamp: Date.now(),
          usage: { input: 1, output: 1, cacheRead: 0, cacheWrite: 0, totalTokens: 2, cost: { input: 0, output: 0, cacheRead: 0, cacheWrite: 0, total: 0 } },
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

    const result = await sdkWorker(new Backend())(role, "Try reading SamplePaper.pdf", {
      ctx,
      project: dir,
      ...(role === "executor" ? { workDir, cleanReset: true } : {}),
      deadline: Date.now() + 15_000,
      signal: new AbortController().signal,
    });
    assert.equal(result.text, `Blocked as expected for ${role}`);
    assert.ok(seenToolResults.some(txt => txt.includes("Blocked direct read on raw PDF") && txt.includes(parsedMd)),
      `Expected PDF guard block with Docling hint for ${role}, got: ${JSON.stringify(seenToolResults)}`);
    assert.ok(!seenToolResults.some(txt => txt.includes("RAW_BINARY_SECRET")));
  }
});
