---
id: '0000000034'
slug: >-
  harden-geminiclient-for-google-genai-3x-continuation-storefalse-and-mocktransport-tests-335
title: >-
  Harden GeminiClient for google-genai 3.x continuation, store=False, and
  MockTransport tests (#335)
labels: []
created: '2026-12-26T11:42:28.764+01:00'
updated: '2026-12-26T11:45:22.251+01:00'
---

## Task Comments

| Commented At | Comment |
| --- | --- |
| 2026-12-26T11:42:28.877+01:00 | Status changed from ready to in-progress |
| 2026-12-26T11:44:37.534+01:00 | Status changed from in-progress to done |
| 2026-12-26T11:45:22.251+01:00 | Status changed from done to complete |


## Summary of Changes

- Handled `TimeoutError` (`ContinuationTimeoutError`) and `ContinuationInterruptedError` in `GeminiClient.extract()`, mapping timeout causes to `ExtractionTimeout` and upstream causes to `UpstreamError`.
- Passed `store=False` to `interactions.create()` in `GeminiClient._call()` and removed `# pragma: no cover`.
- Added `http_options` support to `GeminiClient` and added wire-level `httpx2.MockTransport` and continuation error tests in `tests/school_menu/test_ai_extraction.py` reaching 100% coverage on `client.py`.
