#!/usr/bin/env python3
"""Refuse to start an OCR run whose runner cannot be watched.

Main, 2026-12-11 22:33: the run dispatched at 14:46Z checked out a runner3.py that predated
both the heartbeat and the 15-minute page cap, so four and a half hours passed with no progress
line and a shard stuck on one page looked exactly like a shard that was working. A run we
cannot watch is a run we cannot judge, so the dispatcher now refuses it.

Run from the repository root: python3 preflight.py
"""
import os
import sys

need = {
    'RUNNER_HB_V2': 'the per-page heartbeat marker',
    'HB_VERSION': 'the heartbeat writer',
    'timeout=900': 'the 15-minute per-page cap',
    '_progress-s': 'per-shard progress files',
}

src = 'runner3.py'
if not os.path.exists(src):
    sys.exit('PREFLIGHT REFUSED: %s not found in %s' % (src, os.getcwd()))

text = open(src, encoding='utf-8').read()
missing = [why for key, why in need.items() if key not in text]
if missing:
    print('PREFLIGHT REFUSED: runner3.py lacks ' + ', '.join(missing))
    print('A run started from this code would be blind or could hang on a single page.')
    print('Fix the runner, push it, then dispatch again.')
    sys.exit(1)

print('preflight ok: heartbeat RUNNER_HB_V2, per-page progress files, 15-minute page cap')
