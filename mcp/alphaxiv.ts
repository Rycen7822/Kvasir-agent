import { readStoredCredential, type ExtensionAPI } from "@earendil-works/pi-coding-agent";

export const ALPHAXIV_MCP_NAME = "alphaxiv";
export const ALPHAXIV_MCP_URL = "https://api.alphaxiv.org/mcp/v1";
export const ALPHAXIV_HIDDEN_TOOLS = [
  "follow_researcher",
  "unfollow_researcher",
  "save_papers_to_folder",
  "remove_papers_from_folder",
  "move_papers_between_folders",
  "create_folder",
  "rename_folder",
  "delete_folder",
  "edit_private_paper_metadata",
  "get_upload_instructions",
  "publish_paper",
] as const;

function configuredApiKey(): string | undefined {
  const environmentKey = process.env.ALPHAXIV_API_KEY?.trim();
  if (environmentKey) return environmentKey;
  const credential = readStoredCredential(ALPHAXIV_MCP_NAME);
  if (credential?.type !== "api_key" || typeof credential.key !== "string") return undefined;
  // This one-off API does not resolve secret-manager commands; never send command text as a bearer token.
  if (credential.key.startsWith("!")) return undefined;
  return credential.key.trim() || undefined;
}

/** Register read-only research tools; a file config with the same name takes precedence. */
export default function alphaxivMcp(pi: ExtensionAPI): void {
  const apiKey = configuredApiKey();
  pi.registerMcpServer(ALPHAXIV_MCP_NAME, {
    type: "http",
    url: ALPHAXIV_MCP_URL,
    ...(apiKey ? { headers: { Authorization: `Bearer ${apiKey}` } } : {}),
    exposure: "deferred",
    toolExposure: Object.fromEntries(ALPHAXIV_HIDDEN_TOOLS.map(tool => [tool, "hidden" as const])),
    description: "Read-only alphaXiv paper discovery, PDF analysis, codebases, researchers and notes.",
  });
}
