# China Customs vehicle exports

`config_customs_cn.json` runs the existing `customs_cn` feed for four scopes:
the original 10-code and additional 71-code scopes with the original 242 numeric
partner codes, then the same two HS groups for partner codes `150` (GEO), `151`
(ARM) and `152` (AZE), starting in January 2023. These replaced `337`, `338` and
`339`; retaining both sets preserves native historical identifiers.
All scopes use exports in RMB, native quantity units and annual tariff keys.
The scopes do not overlap, so publication adds the missing observations without
replacing or duplicating the original series. The API combines both by default;
`scope_id` can select either scope.

The additional scope completes the passenger-vehicle families `870360`
(petrol plug-in hybrids), `870370` (diesel plug-in hybrids), and `870380`
(battery-electric vehicles) in the official 2017–2026 codebooks:

| Tariff years | 870360 codes | 870370 codes | 870380 codes |
| --- | --- | --- | --- |
| 2017–2020 | `87036000` | `87037000` | `87038000` |
| 2021 | Seven engine-size sub-codes | Seven engine-size sub-codes | `87038000` |
| 2022–2024 | 28 sub-codes | 28 sub-codes | `87038000` |
| 2025–2026 | 28 sub-codes | 28 sub-codes | `87038010`, `87038090` |

The complete lists are explicit in the configuration. An exact code is queried
only when present in that year's official codebook; other code/year cells are
`not_applicable`. Older codes are retained alongside their tariff year, without
rewriting them as newer codes. When a new tariff year is published, review the
family's codebook and the current partner-code table against the configured
lists; new or replacement identifiers require explicit supplementary scopes.

The weekly job refreshes the latest three months and uses spare slots for gaps,
up to 12 months per scope. All steps set `continue_on_error`: a failed scope
cannot prevent the others being attempted, and the overall job still exits
nonzero if any failed. National-control reconciliation, source row counts,
atomic monthly publication and raw-file retention use the existing feed.

Historical backfill runs separately with a higher `max_months` and a 24-hour
Cloud Run execution limit. Completed months are retained on interruption;
re-running the same scope resumes gaps. Inspect `/trade/customs/china/coverage`
before declaring the expanded series complete. Remove temporary backfill jobs
after their executions finish.

The passenger-car family definition matches [Ember's cleantech methodology](https://ember-energy.org/app/uploads/2025/10/China-Cleantech-Export-Data-Explorer-Data-Methodology.pdf):
PHEVs use both `870360` and `870370`, and BEVs use `870380`. Dataset values and
annual English definitions come directly from Customs, rather than from Ember.
