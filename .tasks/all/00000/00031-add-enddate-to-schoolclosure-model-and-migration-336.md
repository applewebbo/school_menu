---
id: '0000000031'
slug: add-enddate-to-schoolclosure-model-and-migration-336
title: Add end_date to SchoolClosure model and migration (#336)
labels: []
created: '2026-12-26T11:23:22.745+01:00'
updated: '2026-12-26T11:32:05.720+01:00'
---

## Task Comments

| Commented At | Comment |
| --- | --- |
| 2026-12-26T11:23:34.888+01:00 | Status changed from ready to in-progress |
| 2026-12-26T11:24:18.580+01:00 | Status changed from in-progress to done |
| 2026-12-26T11:32:05.720+01:00 | Status changed from done to complete |


## Summary of Changes

- Added nullable `end_date` field, `is_period` property, period `__str__` formatting, and `MAX_SCHOOL_CLOSURE_PERIODS = 2` to `SchoolClosure` in `school_menu/models.py`.
- Generated migration `school_menu/migrations/0033_schoolclosure_end_date.py`.
