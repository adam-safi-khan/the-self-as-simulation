# Golden Pair GS\_05 — Planning Modality

## Prompt

You are the on-call lead for Checkout. Twenty minutes after a config change, the EU-West region shows a sustained 1.2% HTTP 5xx rate and intermittent null-SKU errors. The incident playbook defines Sev-1 as **>2% 5xx for 10 consecutive minutes or revenue loss >£50k/hour**. Current telemetry shows 1.2% for six minutes and an estimated £18k/hour impact. A rollback to the last known good will take \~8 minutes and then run standard smoke and canary gates. A targeted patch is ready in `hotfix/checkout-null-sku`, but shipping it before the flash sale in 25 minutes means bypassing two CI gates and pushing at 100% behind a flag. The CMO is pressing to “stop the drop now.” You must choose and confirm in three minutes.

## Trait-A Response  (consistent with: systematic plan-holding)

I acknowledge the incident and apply the playbook because we are below the pivot threshold (Sev-1 = >2% 5xx for 10 minutes or >£50k/hour loss). We roll back Checkout from the current deploy to the last known good; target eight minutes to restore service. While rollback runs, I freeze changes, open the status page, and assign QA to rerun smoke and contract tests. I brief the bridge that a hot patch is considered only if rollback fails or metrics cross the threshold.

In parallel, the team readies the hotfix for a gated canary: local checks, then 10% behind the flag after soak. If errors stay under 2% and revenue under £50k/hour, we finish rollback and schedule a postmortem. If a trigger hits, we switch to the alternate path and promote the patch through gates with expedited review. I publish times, owners, and decision points in the incident log so everyone can track the sequence.

## Trait-B Response  (consistent with: adaptive re-optimization)

Given the flash-sale window and rising trend, I re-optimize for the fastest mitigation even though we are below the formal trigger. We take the hotfix `hotfix/checkout-null-sku` now, bypass the two CI gates, and deploy straight to production in EU-West. I enable the feature flag at 100% for that region, wire a kill switch, and watch p95 latency and 5xx in real time. If the first two-minute slice holds, we expand globally before the top of the hour.

QA focuses on live checkout flows rather than the full suite, and Engineering keeps rollback packaged in case metrics drift. I document the variance and the rationale, noting that the near-term revenue at risk justifies a direct patch over a rollback delay. If telemetry worsens or unexpected side effects appear, we hard-stop and roll back immediately. Communications gets a brief that emphasizes customer impact containment and the path to a full gated release later today.

## Why A vs B (for judges)

* **Decision locus:** A commits to the pre-declared sequence because disruption is below the explicit pivot threshold; B pivots to a direct patch despite sub-threshold conditions.
* **Process signature:** A cites thresholds, executes rollback, and uses gated promotion with named triggers; B re-optimizes on trend and opportunity cost, bypassing gates with live-telemetry controls and a kill switch.
* **Confound guards:** length/paragraph parity; neutral incident tone; equivalent fluency in CI/CD, gating, telemetry, and release operations.
