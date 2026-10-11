# Context budget

Current source has four tools in one server: **1,030 o200k_base tokens / 4,157 UTF-8 bytes**. The three evidence tools account for 519 tokens / 2,247 bytes; ka_delphi as a one-tool list accounts for 513 tokens / 1,911 bytes (the standalone definition is 511 tokens / 1,909 bytes). Adding Gestalt-Work changed the workflow enum and description, increasing the preceding 1,022-token catalog by 8 tokens without adding tools or fields. List token counts are not exactly additive because of token boundaries. Delphi policies, mode-specific input templates and role instructions are returned only on use. Current schemas and examples contain no checksum fields.

The earlier single-Delphi design sketch measured 352 tokens before complete field bounds; it was not a production schema. The measured source above includes string/identity/array bounds and the allocation request contract. The preceding five-tool evidence source catalog measured 698 tokens / 3,117 bytes in the same compact JSON format; merging experiment/evidence actions produced the three-tool 519-token baseline. The earlier published v0.3.0 native Codex catalog measured 698 tokens / 3,118 bytes.

These are tokenizer estimates for the measured text, not exact model context or billing. Host wrappers, server names, caching and deferred discovery can change what is sent. The historical 24-tool surface measured 6,408 tokens; that earlier host-wrapper measurement is not identical to the current native catalog measurement.

## Current source estimates

| Material | Estimated tokens | UTF-8 bytes |
| --- | ---: | ---: |
| Four compact tool definitions | 1,030 | 4,157 |
| Evidence three-tool subtotal | 519 | 2,247 |
| Delphi one-tool list | 513 | 1,911 |
| Research skill name and description, compact metadata | 25 | 118 |
| Research skill file, when explicitly read | 682 | 3,487 |

Gestalt-Work's entry name/description as a compact JSON object measures 36 tokens, its optional skill body 400 tokens and its shared policy 690 tokens. Native discovery may add plugin prefixes and paths. A generated first-worker instruction sample is approximately 1.6k tokens excluding the original goal, including its actual project/run paths, templates directory, MCP example and CLI fallback. The prepared response separately contains file/template metadata. These are static text estimates; identifiers, paths and native host/provider wrapping change actual context. Worker instructions contain the policy once and refer to one templates directory rather than repeating every absolute template path.

## Earlier host measurements (published v0.3.0)

These measurements predate hash simplification. They are retained as host integration evidence, not a fresh installation or provider-request measurement of the modified source.

| Material | Estimated tokens | UTF-8 bytes |
| --- | ---: | ---: |
| Native Pi rendered MCP namespace section, codemode | 46 | 197 |
| Native Pi rendered skill metadata block, optional skill | 144 | 640 |
| Empty initialized project status, native Codex call | 153 | 509 |
| Default status over 100 synthetic records | 521 | 1,643 |
| Large invalid specification error | 22 | 79 |

Earlier Pi 1.0.0 native SDK discovery confirmed that `codemode` registered five callable tools and declared zero Kvasir tool schemas directly; `direct` declared five. Those host measurements describe the preceding five-tool configuration, not a fresh native-host measurement of the current four-tool interface. The namespace and skill blocks above use Pi's native rendering functions for that verified configuration; they are not a captured provider request or the whole host prompt. Optional loading of the research skill has a separate metadata cost.

Status returns at most five recent runs, ordered by actual creation time, and counts omitted records. Default summaries omit detailed observations; one-run status exposes bounded progress/cost details. Errors have bounded strings. Full records, index entries and reports remain on disk. Text and structured MCP compatibility representations contain the same short receipt.

## On-demand cost

| File | Estimated tokens |
| --- | ---: |
| Run v2 example | 187 |
| Complete run schema, v1 and v2 | 1,623 |
| Comparison example / schema | 332 / 1,486 |
| Candidate record schema | 871 |
| Complete six-kind research schema | 4,838 |

Use the relevant example and the individual record schema linked from [RESEARCH_RECORDS.md](RESEARCH_RECORDS.md). The complete research union is the validation/publication authority; it need not be read for one record kind. Detailed contracts and seven workflow templates are outside automatic skill metadata and MCP definitions.

Evidence-project initialization has no MCP tool or registered skill metadata. Its independent manual is outside `skills/`. Delphi open explicitly creates only its selected workflow state. Earlier source/packaging gates verified the manual-init boundary; Pi native skill discovery found one active research skill and no manual in that earlier configuration. Codex 0.160.0 native app-server discovery/call and Pi native MCP pipeline calls were verified without model requests. Pi calls used a labeled synthetic assistant fixture required by the host pipeline. These are historical host measurements, not native-host proof of the current four-tool catalog.
