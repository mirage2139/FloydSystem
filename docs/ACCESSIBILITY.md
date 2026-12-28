# Local accessible announcements

FloydSystem Next can export announcement artifacts for a stop board. It never
plays a sound, sends anything over a network, or controls a speaker or a video
screen. The display operator decides how to present the generated files.
No legacy recording or gesture video is downloaded, generated, or reused.

## Event and file contract

`format_announcement(event, "ru" | "en")` formats the validated route, original
destination and announcement phase. An optional integer `remaining_seconds`
reports an ETA only when consistent with that phase. If it is absent, the
formatter does not guess the number of minutes.

`export_announcements(state, now, output_dir, languages=("ru", "en"),
stale_after=120, synthesize=False, sign_manifest=None)` accepts the state from
the board. The clock uses Unix seconds. It cross-checks each event against an
exactly matching real-time arrival, ensures that both the observation and check
are fresh, and checks the approach/arrival phase again at export time.
Approaching is more than 60 and at most 300 seconds; arriving is 0–60 seconds.
Timetabled rows, stale/unavailable states, departed trips and mismatches are
skipped. Approaching estimates round **up** to the next whole minute and are
worded as approximate; arriving says the prediction is within one minute.

Each successfully exported event produces a directory whose name is a SHA-256
digest of source, stop ID, trip ID and phase. A temporary directory is atomically
renamed to commit the completed files; repeating the same event returns no new
entry. The same trip may receive its separate arrival-phase event. Use one
operator-owned output directory per deployment, and keep it through restarts
for persistent deduplication. Retain event directories throughout the service
period; archive them outside an active polling cycle, since deleting them also
removes the exporter deduplication record. Files are immutable once published.

- `announcement.json`: event identity, original route/destination, estimated
  arrival, timestamps, data source, attribution, and per-language artifact
  paths and status.
- `ru.txt`, `en.txt`: UTF-8 text (language selection can limit these files).
- Optional `ru.wav`, `en.wav`: validated PCM WAV only if explicitly requested
  and successfully produced.
- Optional `ru-sign.mp4`, `en-sign.webm`, or corresponding language/extension:
  exact operator-approved local media, if supplied.

The returned list contains the metadata records for newly published events.
Artifact paths are relative to the output directory, not arbitrary provider
strings. Text always remains available even if local speech or reviewed video
is not available.

## Optional speech

The default is text only. `synthesize=True` uses installed eSpeak NG or
eSpeak with known language flags, plain UTF-8 text via stdin, no shell and a
10-second process timeout per phrase. No engine is installed automatically.
For English ASCII phrases only, FFmpeg with the Flite filter is an optional
offline fallback using a fixed internal text filename. It does not substitute
English speech for Russian or silently omit non-ASCII place names. If neither
appropriate local engine can produce a valid WAV, the result records
`audio_status` as `unavailable` or `failed` and no audio path.
Speech quality, unfamiliar place-name pronunciation and accessibility
comprehension still need operator testing; a structurally valid WAV does not
certify any of them.

## Operator-supplied sign-language media

A sign-language clip is not equivalent to a word-for-word translation or a
list of isolated signs. Only supply existing clips whose correct language,
route, destination and complete phrase have been reviewed by a qualified
sign-language professional, and whose use has been licensed/authorized for
this deployment. A manifest records the operator's attestation; the program
does not certify translation accuracy or licensing. The `language` key
selects the announcement locale; the operator must use an appropriate sign
language for the intended audience (for example RSL is not ASL).

Example manifest (illustrative synthetic fixture, no real associated video):

```json
{
  "version": 1,
  "entries": [
    {
      "language": "en",
      "phrase": "Route 12 to Main Square. Expected in approximately 2 minutes.",
      "route": "12",
      "destination": "Main Square",
      "kind": "approaching",
      "video": "reviewed/main-square-2-minutes.webm",
      "license": "CC BY 4.0",
      "approved": true
    }
  ]
}
```

All phrase, route, destination, kind and language fields must exactly match;
no substitution or reuse for a different phrase is performed. The relative
path must reference an existing local regular MP4 or WebM in the manifest
directory; absolute paths, URLs, traversal, symlinks, ambiguous duplicates and
oversized media are rejected. The exporter checks expected container signatures
and copies the clip, but does not decode or evaluate video contents. Keep the
manifest, media, and output directories under trusted operator control;
`approved` and `license` are explicit operator declarations. A missing or
unusable manifest/entry never creates substitute gesture media and never
prevents text announcements.

## Tests

`python -m unittest discover -s tests -p test_accessibility.py`

The tests use synthetic clock, event, route, and small placeholder file
fixtures. They exercise text/ETA formatting, state freshness, exact match
requirements, persistent deduplication, atomic publication, malformed WAV
rejection, missing/failed TTS, safe argument handling and manifest rejection.
The WAV engine tests mock the process. A separate local real-engine smoke test
is appropriate when a suitable engine is present; it is not required for
normal tests.
