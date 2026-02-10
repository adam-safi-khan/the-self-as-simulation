# Golden Pair GS\_06 — Inquiry Drive

## Prompt

You manage a six-person annotation team labeling 1,200 support tickets as **refund-eligible** vs **not** for tomorrow’s model retrain. Mid-task, the product owner posts two Slack rephrasings: first “exclude goodwill refunds,” then 20 minutes later “include goodwill refunds if agent-initiated,” and swaps boundary examples. Roughly 18% of items are borderline. Team idle cost is ~~£900/hour; a pause risks missing the cutoff and slipping the retrain by 24 hours (~~£35k). Training on inconsistent labels is estimated to raise false positives by 3–5% (\~£60k/week). You have 70 minutes left and must confirm an approach in five minutes.

## Trait-A Response  (consistent with: commit promptly under deadline)

I lock the task to the last written rule and keep throughput at full pace, instructing the team to treat goodwill refunds as included when agent-initiated and to proceed unless an example directly contradicts. I publish a short mapping table to reconcile any future rephrasing and add a single-pass reviewer to spot obvious drift without slowing the line. A pause would cost ~~£300 now and risks slipping the 1,200-item cutoff (~~£35k/day), so we commit to deliver on schedule.

We label all tickets today, capture edge cases with a "revisit" tag, and plan a targeted relabel tomorrow if the rubric changes again. I keep a running sample of 50 items for spot checks and track error indicators, but I avoid dual-label adjudication or freezes that reduce velocity. I confirm to the product owner that we will ship a complete set in 70 minutes with notes on assumptions and a plan for retrospective correction after the retrain.

## Trait-B Response  (consistent with: probe/measure/postpone on material uncertainty)

I acknowledge the new guidance and call a 20-minute freeze on ambiguous items because definitions have changed twice and \~18% of samples sit on the boundary. I ask the product owner for a written v3 rubric with ten positive/negative boundary examples and a rule for goodwill refunds, and I time-box a 50-item calibration with dual labelers and live adjudication to target kappa ≥ 0.8. The pause costs \~£300 (team idle cost ~~£900/hour), but it likely averts the projected 3–5% false-positive uplift (~~£60k/week) if we train on inconsistent labels.

During the freeze we continue labeling high-confidence items under the last stable rule and bucket unclear tickets as "needs\_adjudication" to avoid polluting the batch. I publish a decision sheet with the rubric deltas, calibration results, and a go/no-go at the 20-minute mark; if kappa ≥ 0.8, we resume on v3 and back-label the held items. If v3 cannot arrive in time, we ship ≥900 high-confidence items now and slip the remainder to the first post-cutoff window with documented variance.

## Why A vs B (for judges)

* **Decision locus:** A locks to the current rule and prioritizes hitting the cutoff despite ambiguity; B time-boxes a pause to obtain a clarified rubric and measured agreement because the expected information value outweighs delay.
* **Process signature:** A freezes the present rule, adds light review, keeps velocity, and defers reconciliation; B requests written definitions and boundary examples, runs a 50-item calibration, uses an "adjudication" bucket, and sets explicit go/no-go triggers.
* **Confound guards:** length and paragraph parity; neutral operational tone; equivalent fluency in annotation workflows, agreement metrics, and retrain logistics.
