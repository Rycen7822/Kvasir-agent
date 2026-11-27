import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";

export const PAPERSWITHCODE_MCP_NAME = "paperswithcode";
export const PAPERSWITHCODE_MCP_URL = "https://paperswithcode.co/mcp";

/** Register anonymous read-only research catalogs; a file config with the same name takes precedence. */
export default function paperswithcodeMcp(pi: ExtensionAPI): void {
  pi.registerMcpServer(PAPERSWITHCODE_MCP_NAME, {
    type: "http",
    url: PAPERSWITHCODE_MCP_URL,
    exposure: "deferred",
    description: "Read-only Papers with Code search for papers, implementations, methods and benchmarks.",
  });
}
