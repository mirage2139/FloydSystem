# FloydSystem Next Implementation Plan

> For agentic workers: implement each independent component with its tests first
> and verify the combined tree before publication.

**Goal:** A runnable local data pipeline and operator dashboard that stays honest
when transport data is missing or stale.

**Architecture:** Provider returns a normalized stop snapshot. State layer
validates it, maintains last known arrivals and announcement event history.
Runner writes atomic per-stop state; read-only localhost dashboard consumes it.
Historical sources remain separate.

**Tech stack:** Python 3.12 standard library; optional provider dependencies only
if documented. **Spec:** docs/superpowers/specs/2026-12-28-floyd-next-design.md.

- [x] Provider: official data source, normalized arrivals, bounded requests,
  labeled fixtures, stale/invalid input and no-data tests.
- [x] State: freshness, failure retention, two announcement thresholds,
  persistence, deduplication and restart tests.
- [x] Dashboard: bounded state reads, HTML escaping, local-only read-only UI,
  freshness recalculation and malformed state tests.
- [x] Runner: explicit config, per-stop failure isolation and stable filenames,
  manual one-shot or explicit continuous poll. Test failure and recovery.
- [x] Integration: merge exact reviewed sources, run unit suite and local HTTP
  smoke check if available. Document live provider limitations and usage.

Verification: 50 automated local tests passed; the official Föli query returned 22 upcoming arrivals, 12 with a live estimate, and the dashboard rendered the status and both attribution links. This is not a production or physical device test.
