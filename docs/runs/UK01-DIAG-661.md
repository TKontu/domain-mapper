# UK01-DIAG-661: why 3 GB names stayed unmatched after the rename (round 661 / A1)

Item UK-01 (todo.md REGIONS-EST). Base cd4c2d5. Spend: 0 USD (no LLM). Aggregates and cause
classes only (D-003). Primary and served stores, scopes/fa and the r660 source copy not touched.

## Setup (private, not tracked)

Store and pack copied from the UK01-APPLY-660 copy into `.agent-runs/661/a1/`. Offline first: the
cited chunk behind each GB presence and the stored ch_live values. Then one live scratch process
(adapter `_http_get`, DELAY_S 0.6), company search only, `requests 4` (limit 6); no profile,
officers, PSC or filing history. Key loaded from the coordinator `.env` into the process env only.
The run printed: `Contains public sector information licensed under the Open Government Licence v3.0.`

## Cause classes (3 unmatched GB names)

| Class | Names | Evidence |
| --- | ---: | --- |
| non-UK company (Finnish `Oy`), no UK registration under its name | 2 | 0 exact, 0 near titles; one search had 0 results |
| genuinely absent from CH under this name | 1 | 0 exact; nearest title has the words reversed |
| name still not the legal name | 0 | all 3 are structured (schema.org / og) names |
| suffix/punctuation normalization | 0 | no returned title differs only by suffix or punctuation |

Sub-findings: all 3 GB presences come from incidental page text (privacy-policy boilerplate on
EEA/UK transfers, a UK sample-shipping address, a UK certification-scheme mention), not from a UK
office statement. For 1 of the 2 `Oy` names the corporate group has UK companies under a
different (group) name, with one exact match for the group name; the store entity is the Finnish
subsidiary, so matching the group would be wrong.

## Outcome

No matching defect in `named` / `normalize_name`; no code change. UK fill on the copy stays
1 of 4 GB queries matched. The residual misses are upstream: GB presence extraction accepts
boilerplate and incidental mentions.

## Residuals / next

- Tighten GB site presences (ignore privacy/regulatory boilerplate, certification-scheme names)
  or pre-skip foreign legal forms (Oy, AB, GmbH) before a name search; saves requests, adds no match.
- Primary-store entity-names --apply + ch_live run remains planner-assigned.
