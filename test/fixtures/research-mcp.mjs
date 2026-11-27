import { appendFileSync } from "node:fs";
import { createInterface } from "node:readline";

const input = createInterface({ input: process.stdin, crlfDelay: Infinity });
const send = value => process.stdout.write(`${JSON.stringify(value)}\n`);
const result = (id, value) => send({ jsonrpc: "2.0", id, result: value });

input.on("line", line => {
  if (!line.trim()) return;
  const message = JSON.parse(line);
  const { id, method, params = {} } = message;
  if (id === undefined) return;
  if (method === "initialize") {
    result(id, {
      protocolVersion: params.protocolVersion,
      capabilities: { tools: {} },
      serverInfo: { name: "kvasir-hf-fixture", version: "1" },
    });
    return;
  }
  if (method === "tools/list") {
    result(id, { tools: [{
      name: "echo",
      description: "Return a Hugging Face fixture value.",
      inputSchema: {
        type: "object",
        properties: { value: { type: "string" } },
        required: ["value"],
        additionalProperties: false,
      },
    }] });
    return;
  }
  if (method === "tools/call" && params.name === "echo") {
    appendFileSync(process.env.KVASIR_TEST_MCP_LOG, `${params.arguments.value}\n`);
    result(id, {
      content: [{ type: "text", text: params.arguments.value }],
      structuredContent: { value: params.arguments.value },
    });
    return;
  }
  if (method === "ping") {
    result(id, {});
    return;
  }
  send({ jsonrpc: "2.0", id, error: { code: -32601, message: `Unsupported method: ${method}` } });
});
