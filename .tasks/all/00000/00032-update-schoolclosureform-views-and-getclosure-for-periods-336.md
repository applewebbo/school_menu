---
id: '0000000032'
slug: update-schoolclosureform-views-and-getclosure-for-periods-336
title: 'Update SchoolClosureForm, views, and get_closure for periods (#336)'
labels: []
created: '2026-12-26T11:23:22.821+01:00'
updated: '2026-12-26T11:32:05.809+01:00'
---

## Task Comments

| Commented At | Comment |
| --- | --- |
| 2026-12-26T11:24:18.687+01:00 | Status changed from ready to in-progress |
| 2026-12-26T11:26:26.852+01:00 | Status changed from in-progress to done |
| 2026-12-26T11:32:05.809+01:00 | Status changed from done to complete |


## Summary of Changes

- Updated `SchoolClosureForm` to accept optional `end_date`, normalize same-day ranges, validate `end_date >= date` and overlaps, and enforce separate limits (5 single days, 2 extended periods).
- Updated `_closures_context`, `closure_create`, and `get_closure()` to support extended closure periods.
