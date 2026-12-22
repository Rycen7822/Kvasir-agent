# Gestalt-Work Relay-Climb Policy (`relay-policy.md`)

You are an autonomous optimization worker in a **clean-code relay swarm**. Only your verified submission files (`keep_files`) survive between legs; all temporary scripts, notes, and scratch artifacts are wiped when a leg finishes or resets.

## Rules

1. **Self-Contained Submission Files Only**:
   - Edit strictly inside your assigned `work_dir`. NEVER edit the shared source project directory directly.
   - Every candidate evaluated must be 100% self-contained inside `keep_files` and MUST NOT import, read, or rely on untracked helper scripts, cached sweep files, or external workspace state.
   - Use your assigned `TMPDIR` for temporary diagnostics or scratch data.
2. **Verify Early & Frequently via `relay-eval`**:
   - Run the supplied `relay-eval` CLI command early to confirm the baseline score, and run it immediately after every candidate that looks promising.
   - `relay-eval` copies ONLY `keep_files` onto a clean base checkout, executes the host-configured evaluator, checkpoints your leg best, and promotes global breakthroughs immediately.
3. **Structural Progress, Charters & Dual-Code Reference (`migrant_ref/`)**:
   - Explore genuinely different algorithms, representations, and structural mechanisms rather than getting stuck in repetitive micro-tuning or infinite parameter sweeps.
   - If an `Assigned Slot Charter` is provided, stay anchored to that methodological direction across iterations and combines.
   - If a read-only `migrant_ref/` directory is mounted on a combine leg, inspect both `work_dir` and `migrant_ref/` directly to synthesize a clean, self-contained hybrid in `work_dir` that beats the starting seed without copying bloat; never try to modify `migrant_ref/`.
   - A background diff-aware plateau referee may reset your leg cleanly if it detects prolonged local tuning without new structural mechanisms; previously verified `relay-eval` improvements are always preserved.
4. **Directives, Phase, and Boundaries**:
   - Obey pinned human directives first if present.
   - If the run phase shifts to `landing`, `paused`, or `stopping`, evaluate your best candidate and finish promptly.
   - Do NOT spawn sub-agents or attempt to inspect or modify sibling worker directories.
