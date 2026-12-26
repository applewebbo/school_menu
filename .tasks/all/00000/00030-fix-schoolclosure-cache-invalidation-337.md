---
id: '0000000030'
slug: fix-schoolclosure-cache-invalidation-337
title: Fix school_closure cache invalidation (#337)
labels: []
created: '2026-12-26T11:23:22.675+01:00'
updated: '2026-12-26T11:32:05.623+01:00'
---

## Task Comments

| Commented At | Comment |
| --- | --- |
| 2026-12-26T11:23:34.759+01:00 | Status changed from ready to in-progress |
| 2026-12-26T11:24:18.485+01:00 | Status changed from in-progress to done |
| 2026-12-26T11:32:05.623+01:00 | Status changed from done to complete |


## Summary of Changes

- Added `*school_closure:{school_id}:*` to `invalidate_meal_cache()` patterns in `school_menu/cache.py`.
- Added `invalidate_closure_dates()` fallback for non-pattern cache backends and wired it into `SchoolClosure.save()` and `SchoolClosure.delete()`.
