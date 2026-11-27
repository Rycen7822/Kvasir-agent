import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";

export const HUGGINGFACE_MCP_NAME = "huggingface";
export const HUGGINGFACE_MCP_URL = "https://huggingface.co/mcp?bouquet=files";

/** Register the anonymous/read-token Hub preset; a file config with the same name takes precedence. */
export default function huggingfaceMcp(pi: ExtensionAPI): void {
  const token = process.env.HF_TOKEN?.trim();
  pi.registerMcpServer(HUGGINGFACE_MCP_NAME, {
    type: "http",
    url: HUGGINGFACE_MCP_URL,
    ...(token ? { headers: { Authorization: `Bearer ${token}` } } : {}),
    exposure: "deferred",
    description: "Read-only Hugging Face Hub search, repository files, papers and documentation.",
  });
}
