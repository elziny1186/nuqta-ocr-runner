#!/usr/bin/env python3
"""Page-targeted Nuqta OCR for the Egyptian decisions books whose PDF digit
layer is broken.

usage: runner3.py SHARD NSHARDS BUDGET_MINUTES
  shard s takes docs where index % NSHARDS == s
  reads jobs/ocrdec_jobs.json from the data repo
  downloads one PDF at a time (3 s pause between fetches, one stream per host)
  renders each listed page at 300 dpi, scales to 2.4 MP, OCRs with the same
  Nuqta settings as the gazette job, applies gate.py
  pushes every 40 pages to ocrdec/<key>-p<a>-<b>.jsonl -- top-level ocrdec/,
  deliberately NOT incoming/, so the loader does not pick it up until the swap
  resumable: pages already present under ocrdec/ for that doc are skipped
"""
import os, re, sys, json, time, math, base64, subprocess, urllib.parse
from PIL import Image
from gate import gate, strip_bidi, gate_legacy, GATE_VERSION
import collections

PROMPT = 'اقرأ النص في الصورة كما هو مكتوب.'
MTMD = 'llama.cpp/build/bin/llama-mtmd-cli'
MODEL = 'models/nuqta-ocr-0.8b-Q4_K_M.gguf'; MMPROJ = 'models/nuqta-ocr-0.8b-mmproj-f16.gguf'
REPO = 'elziny1186/lawvec-data-backup'
OUT = 'ocrdec'
UA = 'Mozilla/5.0 (compatible; personal-research-bot; polite)'
SLICE = 40
shard, nsh = int(sys.argv[1]), int(sys.argv[2])
budget = float(sys.argv[3]) * 60 if len(sys.argv) > 3 else 300 * 60
W = '/tmp/w'; os.makedirs(W, exist_ok=True)
tok = os.environ['LAWVEC_PAT']
def log(*x): print(time.strftime('%H:%M:%S'), *x, flush=True)
def git(*a, check=True):
    hdr = 'Authorization: Basic ' + base64.b64encode(f'x-access-token:{tok}'.encode()).decode()
    r = subprocess.run(['git', '-c', f'http.extraheader={hdr}', *a], cwd=f'{W}/repo', capture_output=True, text=True)
    if check and r.returncode: print('GIT ERR', a[0], r.stderr.replace(tok, '***')[-300:], flush=True)
    return r

if not os.path.exists(f'{W}/repo'):
    hdr = 'Authorization: Basic ' + base64.b64encode(f'x-access-token:{tok}'.encode()).decode()
    r = subprocess.run(['git', '-c', f'http.extraheader={hdr}', 'clone', '-q', '--depth', '1',
                        f'https://github.com/{REPO}.git', f'{W}/repo'], capture_output=True, text=True)
    if r.returncode: sys.exit('clone failed: ' + r.stderr.replace(tok, '***')[-200:])
git('config', 'user.email', 'ocr@actions'); git('config', 'user.name', 'nuqta-decisions')
git('pull', '-q', '--rebase', check=False)

JOBS = os.environ.get('OCRDEC_JOBS', 'jobs/ocrdec_jobs.json')
jobs = json.load(open(f'{W}/repo/{JOBS}'))
mine = [j for i, j in enumerate(jobs) if i % nsh == shard]
done = {}
os.makedirs(f'{W}/repo/{OUT}', exist_ok=True)
for fn in os.listdir(f'{W}/repo/{OUT}'):
    if not fn.endswith('.jsonl'): continue
    for l in open(f'{W}/repo/{OUT}/{fn}', encoding='utf-8'):
        try: r = json.loads(l)
        except Exception: continue
        done.setdefault(r.get('source_url'), set()).add(r.get('page'))
log('shard', shard, 'docs', len(mine), 'pages already done', sum(len(v) for v in done.values()))

def clean(t):
    t = re.sub(r'(?s) thinking.*?</think>', '', t).replace(' thinking', '').replace('</think>', '').strip()
    t = re.sub(r'^(\s*---+\s*\n)+', '', t).strip()
    return strip_bidi(t)   # bidi formatting marks are layout, not content (2026-12-12b)

def ocr_page(pdf, p):
    base = f'{W}/pg'
    for f in os.listdir(W):
        if f.startswith('pg-') and f.endswith('.png'): os.remove(f'{W}/{f}')
    subprocess.run(['pdftoppm', '-f', str(p), '-l', str(p), '-r', '300', '-png', pdf, base], check=True)
    pngs = [f'{W}/{f}' for f in os.listdir(W) if f.startswith('pg-') and f.endswith('.png')]
    if not pngs: return None
    png = pngs[0]
    im = Image.open(png).convert('RGB'); w, h = im.size; k = math.sqrt(2.4e6 / (w * h))
    if k < 1: im = im.resize((round(w * k), round(h * k)), Image.LANCZOS)
    im.save(png)
    # Main, 2026-12-11 20:50: one degenerate page could hold the OCR call for 50 minutes
    # (timeout 3000) and a shard looked dead while it waited. 15 minutes is far above the ~90 s a
    # healthy page takes; a page that exceeds it is recorded as dropped and the doc moves on.
    try:
        o = subprocess.run([MTMD, '-m', MODEL, '--mmproj', MMPROJ, '--image', png, '--temp', '0',
                            '-c', '8192', '--image-max-tokens', '4096', '-n', '2048', '--jinja', '-p', PROMPT],
                           capture_output=True, timeout=900)
    except subprocess.TimeoutExpired:
        log('PAGE TIMEOUT', pdf.split('/')[-1], p)
        try: os.remove(png)
        except Exception: pass
        return None
    os.remove(png)
    return clean(o.stdout.decode('utf-8', 'replace'))

def push(rows, key, a, b):
    if not rows: return
    fn = f'{OUT}/{key}-p{a}-{b}.jsonl'
    with open(f'{W}/repo/{fn}', 'w', encoding='utf-8') as f:
        for r in rows: f.write(json.dumps(r, ensure_ascii=False) + '\n')
    git('add', fn); git('commit', '-q', '-m', f'{key} pages {a}-{b} ({len(rows)} rows)')
    for attempt in range(4):
        if git('push', '-q', 'origin', 'HEAD:main', check=False).returncode == 0: break
        git('pull', '-q', '--rebase', check=False); time.sleep(10 * (attempt + 1))
    log('pushed', fn, len(rows))

# Main, 2026-12-11 22:33: the 14:46Z run could not be watched at all - the heartbeat only
# reached the code at 18:36Z, after the jobs had checked out their copy - and four and a half
# hours went by without one line of progress. Three changes: a progress line per page from the
# very first page, one file per shard so pushes never rebase against each other, and a push at
# least every 3 minutes even when a single page is slow.
HB_VERSION = 'RUNNER_HB_V2'
HB = f'{OUT}/_progress-s{shard}.jsonl'
_hb_last = [0.0]


def heartbeat(key, page, seen, rows_kept, note=''):
    line = json.dumps({'shard': shard, 'nshards': nsh, 'key': key, 'page': page,
                       'pages_seen': seen, 'rows_kept': rows_kept,
                       'minutes': round((time.time() - t0) / 60, 1),
                       'note': note, 'hb': HB_VERSION}, ensure_ascii=False) + '\n'
    path = f'{W}/repo/{HB}'
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, 'a', encoding='utf-8') as f: f.write(line)
    except Exception as e:
        log('heartbeat write err', repr(e)[:100]); return
    if time.time() - _hb_last[0] < 180: return
    _hb_last[0] = time.time()
    try:
        git('add', HB)
        if git('commit', '-q', '-m', f'progress shard {shard} page {page}', check=False).returncode == 0:
            for attempt in range(3):
                if git('push', '-q', 'origin', 'HEAD:main', check=False).returncode == 0: return
                git('pull', '-q', '--rebase', check=False); time.sleep(5 * (attempt + 1))
    except Exception as e:
        log('heartbeat err', repr(e)[:100])


t0 = time.time(); total = 0
for j in mine:
    if time.time() - t0 > budget: log('budget reached'); break
    have = done.get(j['source_url'], set())
    # 2026-12-12: a page the gate refused is settled, not pending. Before this the doc kept
    # coming back, re-fetching the whole book every run to re-read one page it will always
    # refuse. The stamp makes the skip reversible: bump GATE_VERSION and the pages return.
    settled, prev_dropped = set(), []
    _dp = f'{W}/repo/{OUT}/{j["key"]}-dropped.json'
    try:
        _d = json.load(open(_dp, encoding='utf-8'))
        if isinstance(_d, dict) and _d.get('gate_version') == GATE_VERSION:
            prev_dropped = [e for e in _d.get('pages', []) if isinstance(e, dict)]
            settled = {e['page'] for e in prev_dropped if e.get('reason') not in ('page_err', 'no_text')}
    except Exception:
        pass
    # 2026-12-11 23:13: THE bug behind eight silent shards. For a doc with an explicit page list,
    # `have` was never subtracted - only the whole-book branch below filtered by it - so every run
    # re-OCR'd every doc from its first page. Shard 4 spent 258.9 minutes re-reading 1163534, which
    # was already complete at 13:27, produced byte-identical rows, and every commit came back
    # "nothing to commit". Filter here, and say how much was skipped.
    todo = [p for p in j['pages'] if p not in have and p not in settled] if j['pages'] != 'all' else None
    if todo is not None and j['pages'] != 'all':
        log('resume', j['key'], 'skipped', len(j['pages']) - len(todo), 'todo', len(todo))
    if todo == []: log('skip (done)', j['key']); continue
    pdf = f'{W}/{j["key"]}.pdf'
    if not (os.path.exists(pdf) and os.path.getsize(pdf) > 50000):
        log('fetch', j['key'], j['pdf_url'][:90])
        r = subprocess.run(['curl', '-sL', '-m', '900', '-A', UA, '-w', '%{http_code}', '-o', pdf, j['pdf_url']],
                           capture_output=True, text=True)
        if r.stdout.strip() != '200' or not os.path.exists(pdf) or os.path.getsize(pdf) < 50000:
            log('FETCH FAIL', j['key'], r.stdout.strip()); 
            try: os.remove(pdf)
            except Exception: pass
            time.sleep(5); continue
        time.sleep(3)
    if todo is None:
        o = subprocess.run(['pdfinfo', pdf], capture_output=True, text=True).stdout
        m = re.search(r'Pages:\s+(\d+)', o)
        if not m: log('NOPAGES', j['key']); os.remove(pdf); continue
        npages = int(m.group(1)); log('whole book', j['key'], npages, 'pages')
        todo = [p for p in range(1, npages + 1) if p not in have and p not in settled]
        if not todo: log('skip (done)', j['key']); os.remove(pdf); continue
    rows = []; dropped = []; a = todo[0]; seen = 0; last_p = a - 1
    for p in todo:
        if time.time() - t0 > budget: break
        seen += 1
        _ps = time.time()
        heartbeat(j['key'], p, seen, total, 'start')
        try: s = ocr_page(pdf, p)
        except Exception as e:
            log('PAGE ERR', j['key'], p, repr(e)[:120]); dropped.append({'page': p, 'reason': 'page_err', 'detail': repr(e)[:200]})
            heartbeat(j['key'], p, seen, total, 'page_err'); continue
        if not s:
            dropped.append({'page': p, 'reason': 'no_text'})
            heartbeat(j['key'], p, seen, total, 'no_text %.0fs' % (time.time() - _ps)); continue
        ok, why, m = gate(s)
        if not ok:
            dropped.append({'page': p, 'reason': why,
                            'metrics': {k: round(v, 4) for k, v in m.items() if isinstance(v, float)},
                            'text': s[:4000]})
            log('gate', j['key'], p, why, 'ar=%.3f orphan=%.3f rare=%.3f' % (m['arabic_ratio'], m['diacritic_ratio'], m['rare_ratio']))
            heartbeat(j['key'], p, seen, total, 'gate %.0fs' % (time.time() - _ps)); continue
        if not gate_legacy(s)[0]:
            log('recovered', j['key'], p, 'old reason', gate_legacy(s)[1],
                'ar=%.3f orphan=%.3f' % (m['arabic_ratio'], m['diacritic_ratio']))
        rows.append({'source': j['source'], 'jur': 'eg', 'type': j.get('type') or 'book',
                     'title': j['title'], 'court': j.get('court'), 'source_url': j['source_url'],
                     'page': p, 'ocr': 'nuqta', 'file': os.path.basename(pdf), 'seq': p, 'text': s})
        total += 1
        last_p = p
        heartbeat(j['key'], p, seen, total, 'kept %.0fs' % (time.time() - _ps))
        if len(rows) >= SLICE:
            push(rows, j['key'], a, p); rows = []; a = p + 1; last_p = p
    # 2026-12-11 23:12: this used to label the final slice with todo[-1], the last page in the
    # job list, so a slice cut short by the budget was filed as e.g. p356-961 with 14 rows - a
    # 600-page range that was never OCRed. The name now ends at the last page actually read.
    if rows: push(rows, j['key'], a, last_p)
    if dropped:
        keep = {d['page'] for d in dropped}
        merged = [e for e in prev_dropped if e.get('page') not in keep] + dropped
        with open(f'{W}/repo/{OUT}/{j["key"]}-dropped.json', 'w', encoding='utf-8') as f:
            json.dump({'gate_version': GATE_VERSION, 'key': j['key'], 'pages': merged}, f, ensure_ascii=False)
        git('add', f'{OUT}/{j["key"]}-dropped.json')
        git('commit', '-q', '-m', f'{j["key"]} dropped pages ({len(dropped)})', check=False)
        git('push', '-q', 'origin', 'HEAD:main', check=False)
    os.remove(pdf)
    _tally = dict(collections.Counter(d['reason'] for d in dropped)) if dropped else {}
    log('doc done', j['key'], 'ocr rows', total,
        ('refused %d %s' % (len(dropped), _tally)) if dropped else 'refused 0',
        'elapsed', round((time.time() - t0) / 60, 1), 'min')
# Main, 2026-12-11 22:33: push the tail of the progress file before the job ends, otherwise the
# last minutes before a budget stop are exactly the ones nobody can see.
try:
    git('add', HB)
    if git('commit', '-q', '-m', f'progress shard {shard} final', check=False).returncode == 0:
        for attempt in range(3):
            if git('push', '-q', 'origin', 'HEAD:main', check=False).returncode == 0: break
            git('pull', '-q', '--rebase', check=False); time.sleep(5 * (attempt + 1))
except Exception as e:
    log('final heartbeat err', repr(e)[:100])
log('shard', shard, 'finished, rows', total, 'minutes', round((time.time() - t0) / 60, 1))
