# Investigation result

Use the applicable fields without inventing measurements. This format does not certify a claim.

## Executive summary

- Direction, intent & tier: `<direction_id>` / `<intent>` / `structural | engineering_tweak`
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

Actual run IDs, metrics, seeds, config/environment, boundary/OOD checks, and artifact/log paths. Record comparable conditions or the differences that prevent comparison. When applicable, include:
- **Smoke-test profiling** (substantial changes): expected vs observed data-loading and step time, projected full runtime, accelerator/GPU verification, and resource contention notes.
- **Failure triage** (OOM/NaN/crash/divergence): classify as `fixable_engineering` | `implementation_pivot` | `principled_abandon` with concrete root cause.
- **Single-model vs ensemble & compute separation**: report standalone single-model score alongside any ensemble/TTA score, separate search/tuning compute from final selected-candidate evaluation/inference cost, and note inference-time multiplier.
- **Methodology hygiene**: state exact estimand & quantifier order, censoring/failure count & rate kept in the denominator, and validation-reuse status (`fresh_holdout` | `iterative_proxy` | `retrospective_reused`).
Keep failures, timeouts, divergent seeds, missing data, controls, and negative findings visible. Honest `inconclusive` is a valid outcome.

## Interpretation and next decision

Separate explanation from direct evidence. State remaining limitations and whether a surgical repair, discriminating experiment, boundary/robustness confirmation, pivot, or calibrated stopping is useful. Provide the complete file path and any unfinished work; do not make scientific approval a prerequisite for delivery.
