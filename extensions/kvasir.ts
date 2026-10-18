import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";
import { registerKvasir } from "../src/extension.ts";

export default function kvasir(pi: ExtensionAPI) {
  registerKvasir(pi);
}
