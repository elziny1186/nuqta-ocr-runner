#!/usr/bin/env python3
"""refill.py - keep the OCR fleet full without a human in the loop.

Runs from .github/workflows/refill.yml on a cron. It counts the OCR jobs that are
queued or running across every matrix2 run, then dispatches the next ids from
jobs/queue.txt, one run per id, and removes the ids it dispatched from the queue.

Safety:
  * queued counts as busy, so a job dispatched but not started is never sent twice;
  * at most CAP ids go out per tick, and a queue line is only removed after its
    dispatch returned success;
  * any queue id that already appears as a job in a recent run is dropped from the
    queue without being dispatched, so a hand dispatch and a tick can never send
    the same job twice.

The dispatch endpoint returns 500 with an empty body now and then under load
(observed 2026-12-10: a run created on the fifth try after four 500s). Those are
flakes, not refusals, so every call is retried a few times with a short backoff.
"""
import json, os, subprocess, sys, time, urllib.error, urllib.request

REPO = os.environ.get('GITHUB_REPOSITORY', 'elziny1186/nuqta-ocr-runner')
TOKEN = os.environ.get('GH_TOKEN') or os.environ.get('GITHUB_TOKEN')
TARGET = int(os.environ.get('TARGET', '15'))   # jobs we want busy
CAP = int(os.environ.get('CAP', '3'))          # most dispatched by one tick
WORKFLOW = '.github/workflows/matrix2.yml'
QUEUE = 'jobs/queue.txt'
SLICE = os.environ.get('SLICE', '40')
ACTIVE = {'queued', 'in_progress', 'waiting', 'pending'}
TRANSIENT = {500, 502, 503, 504}


def _api(path, method='GET', body=None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request('https://api.github.com' + path, data=data, method=method)
    req.add_header('Authorization', 'Bearer ' + TOKEN)
    req.add_header('Accept', 'application/vnd.github+json')
    if data is not None:
        req.add_header('Content-Type', 'application/json')
    with urllib.request.urlopen(req, timeout=30) as r:
        raw = r.read()
        return json.loads(raw) if raw else {}


def api(path, method='GET', body=None, attempts=4):
    """One API call, retried on transient 5xx and connection errors."""
    last = None
    for i in range(attempts):
        try:
            return _api(path, method, body)
        except urllib.error.HTTPError as e:
            last = e
            if e.code not in TRANSIENT or i == attempts - 1:
                raise
            print(f'transient HTTP {e.code} on {method} {path}, retry {i + 1}/{attempts - 1}')
        except urllib.error.URLError as e:
            last = e
            if i == attempts - 1:
                raise
            print(f'transient {type(e).__name__} on {method} {path}, retry {i + 1}/{attempts - 1}')
        time.sleep(5 + 5 * i)
    raise last


def job_id(name):
    """'ocr (memo-46, 0)' -> 'memo-46'."""
    if not name.startswith('ocr ('):
        return None
    return name[5:].split(',')[0].strip() or None


def scan():
    """Return (busy count, every job id that already has a run)."""
    busy, seen = 0, set()
    runs = api(f'/repos/{REPO}/actions/runs?per_page=30', attempts=3).get('workflow_runs', [])
    for run in runs:
        jobs = api(f"/repos/{REPO}/actions/runs/{run['id']}/jobs?per_page=100", attempts=3).get('jobs', [])
        for j in jobs:
            jid = job_id(j.get('name', ''))
            if jid:
                seen.add(jid)
            if (run.get('path') == WORKFLOW and run.get('status') in ACTIVE
                    and j.get('status') in ACTIVE):
                busy += 1
    return busy, seen


def summary(lines):
    path = os.environ.get('GITHUB_STEP_SUMMARY')
    if path:
        with open(path, 'a', encoding='utf-8') as f:
            f.write('\n'.join(lines) + '\n')


def commit_queue(lines, message):
    with open(QUEUE, 'w', encoding='utf-8') as f:
        f.write('\n'.join(lines) + ('\n' if lines else ''))
    subprocess.run(['git', 'config', 'user.name', 'refill-bot'], check=True)
    subprocess.run(['git', 'config', 'user.email', 'refill-bot@users.noreply.github.com'], check=True)
    subprocess.run(['git', 'add', QUEUE], check=True)
    if subprocess.run(['git', 'diff', '--cached', '--quiet']).returncode == 0:
        print('queue unchanged, nothing to commit')
        return
    subprocess.run(['git', 'commit', '-qm', message], check=True)
    for i in range(5):
        subprocess.run(['git', 'pull', '-q', '--rebase'], check=False)
        if subprocess.run(['git', 'push', '-q']).returncode == 0:
            print('queue updated')
            return
        time.sleep(5 + 3 * i)
    print('queue push did not land after 5 tries')


def main():
    busy, seen = scan()
    need = max(0, min(CAP, TARGET - busy))
    print(f'busy={busy} target={TARGET} need={need} already_dispatched={len(seen)}')
    summary([f'busy={busy} target={TARGET} need={need} already_dispatched={len(seen)}'])

    raw = [l.strip() for l in open(QUEUE, encoding='utf-8') if l.strip() and not l.startswith('#')]
    lines = []
    stale = []
    for line in raw:
        jid = line.split()[0]
        if jid in seen:
            stale.append(jid)
        else:
            lines.append(line)
    if stale:
        print('dropping ids that already have a run:', ', '.join(stale))
        summary(['dropped already-dispatched: ' + ', '.join(stale)])

    if need == 0:
        print('nothing to do')
        summary(['nothing to do'])
        if stale:
            commit_queue(lines, 'refill: prune ' + ', '.join(stale))
        return
    picked, rest = lines[:need], lines[need:]
    if not picked:
        print('queue empty, nothing to dispatch')
        if stale:
            commit_queue(lines, 'refill: prune ' + ', '.join(stale))
        return

    done, failed = [], []
    for line in picked:
        try:
            jid, jobs_file = line.split()
        except ValueError:
            print('bad queue line, skipping:', line)
            failed.append(line)
            continue
        try:
            api(f'/repos/{REPO}/actions/workflows/matrix2.yml/dispatches', 'POST',
                {'ref': 'main', 'inputs': {'jobs_file': jobs_file, 'jobs_filter': jid, 'slice': SLICE}},
                attempts=4)
            print('dispatched', jid, 'from', jobs_file)
            done.append(line)
        except Exception as e:
            print('dispatch failed', jid, type(e).__name__, e)
            failed.append(line)

    remaining = [l for l in lines if l not in done]
    if done:
        commit_queue(remaining, 'refill: dispatch ' + ', '.join(d.split()[0] for d in done))
        summary(['dispatched ' + ', '.join(d.split()[0] for d in done)])
    if stale:
        summary(['dropped already-dispatched: ' + ', '.join(stale)])
    if failed:
        print('still queued after failure:', failed)
        summary(['dispatch failed: ' + ', '.join(failed)])
    if not done:
        if stale:
            commit_queue(remaining, 'refill: prune ' + ', '.join(stale))
        sys.exit('no dispatch succeeded')


main()
