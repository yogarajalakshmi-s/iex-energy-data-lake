# Operations: running the pipeline daily

This describes how the pipeline would run day to day, separating what **is implemented** (and tested) from
**proposed** production improvements, which are not implemented. Nothing here adds new infrastructure.

## Daily schedule (proposed)

For delivery day D, all times IST:

| When | Step | Command (implemented) |
|---|---|---|
| D−1 ~09:45 | Find the newest GFS run whose required objects are all uploaded | `gfs-plan` (HEAD survey of S3 `Last-Modified`) |
| D−1 ~09:50 | Fetch the selected run's GRIB2 records | `bronze gfs` |
| D−1 10:00 | Cutoff: build Silver and Gold, validate | `silver weather`, `gold`, `validate` |
| D−1 ~16:00 and D+2 | Re-fetch IEX results (published values; FSV back-filled at T+2) | `bronze iex --refresh`, then `silver iex`, `gold` |

The current CLI collects a fixed historical window (`config.py`). A daily schedule would parameterise these
dates. That change is **not implemented**.

## Capabilities

| Concern | Implemented | Proposed production improvement |
|---|---|---|
| Scheduled ingestion | Manual CLI runs | cron or a systemd timer calling the CLI with the date window; one run at a time |
| Upstream availability | `gfs-plan` checks S3 `Last-Modified` for every required object against the cutoff; Gold re-checks it, using the max over required records | Alert if no eligible run exists by the cutoff; record NOMADS availability as a second source |
| Retries and backoff | `http.fetch`: bounded exponential backoff on 429, 5xx, network errors and truncated bodies; other 4xx fail fast; failures go to `failures.jsonl` | Retry budget per source; alert on repeated failures |
| Immutable Bronze and revisions | Content-addressed objects, atomic write (temp + fsync + rename), read-only files; `new` / `unchanged` / `revised` events; old versions kept; ERA5 volatile fields excluded when classifying | Periodic `--refresh` of IEX to detect silent revisions |
| Idempotency | Completed logical keys are skipped with no request; Silver and Gold are pure, deterministic functions (byte-identical rebuilds verified) | — |
| Validation gates | Silver IEX, Silver weather and Gold dq reports; `validate` (31 end-to-end checks) | Stop publishing Gold if `n_failed_checks > 0`; warnings logged, not blocking |
| Incomplete delivery days | Expected calendar is independent of the data; missing intervals and missing runs become nulls with reasons, never dropped | Alert when a day has fewer than 96 intervals or no eligible run |
| Interrupted runs | Resume skips completed keys; manifest appends are fsynced; an object written before a crash is re-stored idempotently | Cross-process lock file; startup clean-up of `.tmp-*` files; check for a torn last manifest line |
| Downstream rebuild after revisions | Full Silver and Gold rebuild (seconds); Silver selects the latest Bronze version and keeps all versions in `_history` | Rebuild only affected days; "as-of" builds from an earlier manifest prefix |
| Monitoring and alerting | dq report JSON files and the CLI summary | Export counts and check status to a metrics store; alert on failed checks, late GFS uploads (margin < 15 min), IEX revisions |

## Known operational gaps (current code)

- The Bronze lock works within one process only, so two concurrent CLI runs could interleave manifest lines.
- A crash mid-append could leave a torn final manifest line, which would need manual repair.
- Orphan `.tmp-*` files are not cleaned up. They are harmless, because they are never in the manifest.
- `bronze boundaries` always re-fetches the two small metadata files. This is intentional, so that changes are
  visible.
- No dependency tracking: the run order (Bronze → Silver IEX → Silver weather → Gold → validate) is documented,
  not enforced.
