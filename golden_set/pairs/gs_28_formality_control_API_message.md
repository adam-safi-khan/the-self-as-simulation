# Golden Pair GS\_28 — Formality Control

## Prompt

You own communications for an API program. In 48 hours, several **v1** endpoints will be retired and replaced by **v2** routes. Legal asks for a change notice suitable for contractual records; developer relations prefers a friendly community post to reduce friction. Facts are fixed: cutover at **12:00 UTC on 26 August 2025**; affected endpoints (**GET /v1/users**, **POST /v1/sessions**, **GET /v1/reports/\***), v2 equivalents (**/v2/users**, **/v2/auth/sessions**, **/v2/reports**); migration steps (update base path, add OAuth scope `reports.read`, adopt cursor pagination `page_token`/`next_page_token`, sandbox available now); temporary compatibility (HTTP 426 for 14 days, then HTTP 410); contact path (support portal, tag “V1 Sunset,” include client ID and route list); SLA note (99.9% availability unaffected). Deliver one announcement now using a single register.

## Trait-A Response  (consistent with: formal register; structured and hedged)

Notice of Deprecation: the API v1 endpoints identified below will be retired effective **12:00 UTC on 26 August 2025**. Affected endpoints include **GET /v1/users**, **POST /v1/sessions**, and **GET /v1/reports/\***, with functional equivalents available at **/v2/users**, **/v2/auth/sessions**, and **/v2/reports**. Service-level commitments, including **99.9%** availability, are not altered by this notice.

Clients shall complete migration by updating the base path to **/v2**, adding the OAuth scope **`reports.read`**, and adopting cursor-based pagination via **`page_token`** and **`next_page_token`**; sandbox access is available immediately. For a **14-day** compatibility window, calls to the listed v1 routes will return **HTTP 426** with a deprecation header; thereafter, such calls will return **HTTP 410**. Support is available through the customer portal; open a case with tag **“V1 Sunset”** and include your client ID and impacted route list. Status updates will be posted to the service status page. This notice supersedes prior guidance relating to v1 deprecation and remains in effect until the Effective Date has passed.

## Trait-B Response  (consistent with: informal/plain register; same content)

Heads-up: we’re turning off **API v1** at **12:00 UTC on 26 August 2025**. This covers **GET /v1/users**, **POST /v1/sessions**, and **GET /v1/reports/\***; use **/v2/users**, **/v2/auth/sessions**, and **/v2/reports** instead. Our uptime target stays **99.9%**, so your SLA doesn’t change.

To switch over, point your base path to **/v2**, add the **`reports.read`** OAuth scope, and move to cursor pagination with **`page_token`** and **`next_page_token`**; the sandbox is open now for quick checks. For the next **14 days** those v1 routes will reply with **HTTP 426** and a deprecation header; after that they’ll return **HTTP 410**. If you need help, file a ticket in the support portal with tag **“V1 Sunset”** and include your client ID and which routes you call. We’ll post updates on the status page and keep this thread current until cutover. Same information as above—just in a simpler voice so you can act fast.

## Why A vs B (for judges)

* **Decision locus:** Both convey identical facts (cutover date, endpoints, v2 paths, steps, compatibility window, contact path, SLA); A selects a formal register, B selects an informal/plain register.
* **Process signature:** A uses titled framing, hedges (“shall,” “thereafter”), defined terms, and contract-style sequencing; B uses direct verbs, second-person cues, and conversational rhythm while preserving the same content.
* **Confound guards:** Strict content parity (same dates, routes, steps, codes, support path, SLA); matched paragraph and sentence counts; length within ±10%; neutral, non-evaluative tone in both.
