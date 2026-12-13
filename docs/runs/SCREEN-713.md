# SCREEN-713: the scope screen reads services instead of cookie notices (round 717 / A2)

Base 38f6a30. Aggregates only (D-003). Verdicts and readings are LLM-built; no expert. Cost 0.0764 USD (29 calls, cap 0.10), in the spend ledger.
**Result: notices and repeated text fall from 26% to 5% of the sample (both stores). The misread provider is now in scope. In one re-screen of 25 providers on a copy,
4 of 19 targets became in scope and all 6 controls stayed in scope. Three of the 4 are ready for MAP-713, the fourth needs a new crawl first.**

## Cause
Both premises held: the old sample of the known provider was 99% notices and repeats, and its service text comes far later. Three things worked together:
(1) the banner rule wants two button phrases in one short paragraph, but consent tools write the introduction, each button and a cookie list of several chunks apart;
(2) its phrases are English only, and many sites here carry Finnish or Swedish notices; (3) every page opens with the same notice, so each page's turns went to the same text.

## Fix
- New `core/site_notice.py`, called only by the sampler in `core/screen_store.py`: flags introductions, category texts, cookie lists and unrendered tool placeholders, with word lists for about ten languages.
- A paragraph is sampled once per provider; a copy is skipped only if another one is already in the sample. Extra memory: one digest per sampled paragraph. `core/page_boilerplate.py` is untouched, so no chunk changes.

## Samples before and after (0 USD, copies)
| Store | With text | Sample changed | At least half new | Notice or repeat, mean share | Samples at least half notice or repeat |
| --- | ---: | ---: | ---: | ---: | ---: |
| Map store (round 704) | 39 | 38 | 7 | 26.5% -> 4.9% | 8 -> 0 |
| Side store (712) | 102 | 91 | 20 | 25.6% -> 5.4% | 21 -> 1 |

- The share counts any paragraph with a cookie or consent word, apart from the fix's own rule; a service text with such a word counts too.
- **No service text lost was found.** Of the changed in-scope samples in both stores, two paragraphs without a cookie word are gone without trace: a button link and a news headline. The opening of every new paragraph was read for 12 in-scope providers, and the start of each of the 232 paragraphs the rule flags (and the end of the long ones): all notices.

## Re-screen (rule with sha256 9b66df66 fixed first; model, prompt and pack of the last cloud screen)
Targets: not in scope in the side store, at least 50% of the sample new. Controls: the 6 in-scope providers with the most new text.

| Old status | Providers | in scope | borderline | out of scope | too little text |
| --- | ---: | ---: | ---: | ---: | ---: |
| Target: too little text | 8 | 1 | 2 | 5 | 0 |
| Target: borderline | 4 | 3 | 1 | 0 | 0 |
| Target: out of scope | 7 | 0 | 1 | 6 | 0 |
| Control: in scope | 6 | 6 | 0 | 0 | 0 |

- **MAP-713: take 3** (literal quote, 8 pages and more than 23,000 usable characters each); one fits a segment by its kind of company only, its text does not name the pack's topic, so it is the weakest. **1 only after a new crawl** (3 pages).
- One provider on the map is out of scope here, now on real text instead of notices. The map store was not changed.

## Limits
- One verdict per provider: a change can also be model noise, and 6 controls are few. Four providers with 41-46% new text were left out by the threshold.
- Nearly every sample changed, so `screen --rescreen-changed` would now owe almost every provider a verdict (about 0.003 USD each).
- Still sampled: notices without a cookie word, other languages, single buttons, and "last updated" lines that differ only in date format.
- The `screen` command writes no ledger line on this model route; a private wrapper wrote it.
