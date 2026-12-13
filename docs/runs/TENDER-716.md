# TENDER-716: a won contract is never credited on a contradicting legal form (round 716 / A4)

Base 11d6337. Offline, 0 USD. Aggregates only (D-003).

**Result: the 4 contracts of the sister company, which the old name match credits to a map provider, are now credited to nobody. The 33 stored awards stay the same 33: 33 match by identifier, 0 by name.**

| Name match, per pair of names without their legal form equal | Before | Now |
| --- | --- | --- |
| Two different forms | credited | no match (counted `unmatched`) |
| One form, written differently (short, in full, dots, before or after the name) | credited only if short and without dots | credited |
| Only one side states a form, or the forms agree in part | credited | `ambiguous`: counted, notice printed, not stored |

- **Stored awards:** `tender-match --apply` on a copy of the round 714 store, with the stored search answers (945 awards): 33 by identifier, 0 by name, 0 ambiguous, 912 unmatched; 17 won, 16 lost; nothing stored or updated, all rows identical. The base code gives the same counts. No notice file was asked again.
- **National contracts of TENDER-715**, names only, against the legal names of that run: sister company 4 of 4 credited before, 0 of 4 now. Of the 57 right contracts 0 were credited by name before (55 ambiguous, 2 not found because the form is in full); now 57 of 57, to the right provider.
- **Won or lost:** the notice file is read with the same rule, so a sister company's signed contract is no win either.
- **Other callers:** `normalise_supplier` and `LEGAL_FORMS` are unchanged, so the certificate lookup and the document owner rule behave as before. The certificate helper was not reused: it knows no dotted or full forms and accepts a name without a form.

Limits: stored provider names are often page titles; by them alone none of the 945 awards matches, before or now. `tender-match` does not read the legal names stored with identifiers.
A company that writes two forms ("Oy X Ab") is ambiguous against one that writes one. Forms in full are known for 19 spellings only.
