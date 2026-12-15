# Investigation result

Use the applicable fields without inventing measurements. This format does not certify a claim.

## Executive summary

- Direction & intent: `<direction_id>` / `<intent>`
- Execution/delivery: `completed` | `partial` | `failed` | `cancelled` | `timed_out`
- Hypothesis outcome: `supported` | `refuted` | `inconclusive` | `not_tested`
- Incumbent impact: `improves_incumbent` | `no_improvement` | `regresses_incumbent` | `not_comparable` | `not_evaluated`
- Key metric & evaluation tier: `<metric>` (`proxy` vs `gold`)
- Key changed files / candidate path / git ref:

## What was investigated

Question, fixed input/candidate paths, preserved invariants verified, actual changes, and performed work.

## Three separate outcomes

- Execution/delivery: describe actual terminal facts and any partial/interrupted work.
- Hypothesis: cite direct observations supporting, refuting, or leaving the hypothesis unresolved.
- Candidate: state the exact comparison basis against the baseline and current incumbent (separate proxy vs gold evidence).

## Evidence and conditions

Actual run IDs, metrics, seeds, config/environment, boundary/OOD checks, and artifact/log paths. Record comparable conditions or the differences that prevent comparison. Keep failures, divergent seeds, missing data, controls, and negative findings visible.

## Interpretation and next decision

Separate explanation from direct evidence. State remaining limitations and whether a surgical repair, discriminating experiment, boundary/robustness confirmation, pivot, or calibrated stopping is useful. Provide the complete file path and any unfinished work; do not make scientific approval a prerequisite for delivery.
