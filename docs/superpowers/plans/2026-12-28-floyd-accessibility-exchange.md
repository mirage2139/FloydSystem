# FloydSystem Accessibility & Station Exchange Implementation Plan

> Independent components are test-first, then merged against exact verified main.

Goal: build the remaining local/operator-facing flows while keeping the legacy
prototype and physical devices untouched.

Spec: docs/superpowers/specs/2026-12-28-floyd-accessibility-exchange.md.

- [x] Research Russian operator sources: federal FNIС and regional candidates documented; no permitted live Russian feed was verified, so no adapter activated.
- [x] Implement local accessibility output with optional offline synthesis and
  explicit licensed video mapping; test no replay, expiry, malformed inputs,
  correct phrasing, and unavailable engine behavior.
- [x] Implement authenticated local station snapshot exchange; test identity,
  signature, expiry, replay and bounded atomic persistence.
- [x] Expose accessibility output as explicit optional poll action; test no
  implicit output and separation from state-directory files.
- [x] Verify combined sources, all tests and documented limits.

Result: 87 automated offline tests passed. Real English speech synthesis generated a valid 4.55-second PCM WAV from a synthetic test announcement. Russian voice engine absent, text fallback verified. No physical device or network transport was activated. The nationwide registry distinguishes candidates from actual live coverage.
