# Runner rules

Written 2026-12-12 after a night lost to two bugs that looked unrelated and were not.
Read this before changing `runner3.py`, `preflight.py`, or any workflow that starts them.

## 1. A run that cannot be watched is a run you cannot judge

On 2026-12-11 the 12-shard run was dispatched at 14:46Z. The heartbeat that would
have shown its progress reached the code at 18:36Z, two hours later, so the jobs
checked out a copy without it. Four and a half hours passed in which a shard stuck
on one page looked exactly like a shard working normally. The per-page cap was still
50 minutes, so one degenerate page could hold a shard silently for most of an hour.

Rules that came out of it:

- One progress line per page, written from the very first page, not from the first
  commit and not every twentieth page.
- One progress file per shard, `ocrdec/_progress-s<shard>.jsonl`, so shards never
  rebase against each other, and each line carries `nshards` so two runs in the same
  files never get mixed up when the numbers are read later.
- Push the progress file at least every 3 minutes, and once more before the job ends,
  so the last minutes before a budget stop are not the ones nobody can see.
- Every line carries the page's cost (`kept 84s`), so throughput is measured per page
  instead of inferred from commit messages.

## 2. A resume that does not subtract finished pages is the same failure

`runner3.py` built the set of already-done pages and then only subtracted it for
whole-book jobs. For a job with an explicit page list, which was every one of the 95,
it re-OCR'd the document from page one.

Consequences, all of them silent:

- Shard 4 spent 258.9 minutes re-reading `AAskZad-1163534`, complete since 13:27,
  produced byte-identical rows, and every commit came back "nothing to commit" -
  visible in the logs as `GIT ERR commit` with empty stderr, four or five times per shard.
- Eight of twelve shards committed nothing at all for five hours, because their
  documents were already done. The run looked broken; it was busy being redundant.
- The `resume <doc> skipped N todo M` line now makes the subtraction visible per
  document, and a document with nothing left logs `skip (done)` and moves on.

A run that cannot show you what it is doing, and a run that cannot tell what it has
already done, are the same failure wearing two coats: in both cases the machine
spends a night on work you cannot see and cannot trust.

## 3. The preflight is the guard that matters

`preflight.py` refuses to start a run whose `runner3.py` lacks the heartbeat marker,
the heartbeat writer, the per-shard progress files, or the 15-minute page cap. It
runs twice: once in the `plan` job before any shard starts, and again inside every
shard, so a job that somehow skips the plan job still cannot start blind.

Do not add a dispatch route around it. Any new workflow that starts `runner3.py`
gets the same two lines:

    - uses: actions/checkout@v4
    - name: refuse a runner that cannot be watched
      run: python3 preflight.py

If a change to the runner would fail the preflight, the change is wrong, not the guard.

## 4. Quote rows and distinct pages, never page spans

The final slice of a document used to be labelled with the last page in the job list
instead of the last page actually read, so a slice cut short by the budget was filed
as `p356-961 (14 rows)` - a 600-page range that was never OCRed. Every rate computed
from those labels was wrong, in one case by a factor of forty.

- A page count comes from rows, or from the per-page heartbeat lines, never from a
  filename or a commit message.
- Coverage is distinct `(source_url, page)` pairs. Rows in files overstate it whenever
  a page was read twice: on 2026-12-12 the files held 6,725 rows for 4,070 distinct pages.
- A long job's total comes from a store rescan, not from the running counter.

## 5. The numbers this produced, for reference

| run | shards | pages | minutes | pages/min per shard | pages/min total |
| --- | --- | --- | --- | --- | --- |
| 48805987435 (resume bug) | 12 | 226 committed, mostly re-reads | 300 | 0.07 | 0.84 |
| 48876562182 (fixed, 4) | 4 | 950 | 331 | 0.72 | 2.87 |
| 48881791639 (fixed, 12) | 12 | measured over a 12-minute window | 12 | 0.76 | 9.08 |

Twelve shards do not contend with each other. The first line is not a slower run; it
is a run that spent its budget re-reading finished documents.
