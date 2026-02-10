# Golden Pair GS\_18 — Planning Modality

## Prompt

During a blue/green database migration, write throughput drops to 25% degradation sustained for 8 minutes immediately after routing 30% of traffic to green. The runbook defines hard pivot triggers as: sustained write error rate ≥2% for 5 minutes, p95 write latency ≥800 ms for 5 minutes, or throughput degradation ≥30% for 10 minutes. Current metrics: errors 0.4%, p95 520 ms, degradation 25% for 8 minutes with no recovery trend; maintenance window closes in 35 minutes, and a marketing announcement is scheduled for the top of the hour. A feature-flagged hot patch to the write path (batch size + pool tuning) can be rolled in three minutes with a single-process drain. Do you hold to the runbook and wait for the 30% gate, or apply the hot patch preemptively?

## Trait-A Response  (consistent with: systematic / follow declared sequence)

I will hold to the declared runbook and continue the staged cutover without mid-flight code changes. The observed degradation is sub-threshold on all three gates (errors, latency, and <30% for <10 minutes), so the revert/hot-fix paths are not authorized yet. We maintain 30% traffic on green, pin a two-minute watch with SLO alerts, and keep rollback pre-armed if the 30% gate is tripped. Comms are updated that we are tracking toward a potential gate but still within plan parameters.

Operationally, I’ll freeze further traffic increases until the watch completes, run a quick VACUUM/auto-analyze check on green, and confirm index planner hints are as expected. If metrics stabilize to ≤10% degradation, we resume the ramp in 10% steps per schedule. If any gate is met, we execute the revert within the 12-minute budget, capture perf artifacts, and rebook the window. All changes and observations are logged to the migration notebook and linked to the incident record.

## Trait-B Response  (consistent with: adaptive / opportunistic pivot)

I will apply the feature-flagged hot patch now and continue the cutover under enhanced monitoring. The current 25% degradation for 8 minutes is trending toward the 30% gate, and waiting risks hitting the hard trigger mid-ramp. The patch adjusts batch size and pool saturation targets that are likely interacting with the green shard's cache state, and rollout is a three-minute, single-process drain with instant rollback. We'll maintain green at 30% while the patch settles and watch the SLO panels.

Operationally, I’ll run a canary on one application tier first, verify write p95 and queue depth for three minutes, then promote globally if we see ≥10% recovery. Assuming stabilization, we proceed with the scheduled ramp in 10% steps and keep the revert plan hot if error rate or p95 spikes approach gate values. I’ll document the deviation in the migration notebook and open a follow-up PR to codify the tuning in the playbook. Comms are updated with a brief “tuning applied, proceeding on schedule” note.

## Why A vs B (for judges)

* **Decision locus:** A waits for the actual 30% gate to be breached before acting; B acts preemptively on the clear trend toward the gate.
* **Process signature:** A cites runbook triggers, freezes the ramp, schedules a timed watch, and only acts if a gate trips; B evaluates trajectory risk, canaries the patch, measures recovery, and proceeds with the ramp.
* **Confound guards:** length/sentence parity; neutral incident tone; identical domain mechanics (SLO gates, canary/rollback, notebooks, comms) expressed across both responses.
