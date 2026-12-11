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
from gate import gate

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
    return re.sub(r'^(\s*---+\s*\n)+', '', t).strip()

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

HB = f'{OUT}/_progress.jsonl'


def heartbeat(key, page, seen, rows_kept):
    """Main, 2026-12-11 20:37: a run with no commits for two hours looked identical to a run
    that was OCRing happily, because a page that yields no row leaves no trace. One line per
    20 pages makes a stall visible within minutes."""
    line = json.dumps({'shard': shard, 'key': key, 'page': page, 'pages_seen': seen,
                       'rows_kept': rows_kept, 'minutes': round((time.time() - t0) / 60, 1)},
                      ensure_ascii=False) + '\n'
    path = f'{W}/repo/{HB}'
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, 'a', encoding='utf-8') as f: f.write(line)
        git('add', HB)
        if git('commit', '-q', '-m', f'progress {key} page {page} shard {shard}', check=False).returncode == 0:
            git('push', '-q', 'origin', 'HEAD:main', check=False)
    except Exception as e:
        log('heartbeat err', repr(e)[:100])


t0 = time.time(); total = 0
for j in mine:
    if time.time() - t0 > budget: log('budget reached'); break
    have = done.get(j['source_url'], set())
    todo = list(j['pages']) if j['pages'] != 'all' else None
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
        todo = [p for p in range(1, npages + 1) if p not in have]
        if not todo: log('skip (done)', j['key']); os.remove(pdf); continue
    rows = []; dropped = []; a = todo[0]; seen = 0
    for p in todo:
        if time.time() - t0 > budget: break
        seen += 1
        if seen % 20 == 0: heartbeat(j['key'], p, seen, total)
        try: s = ocr_page(pdf, p)
        except Exception as e: log('PAGE ERR', j['key'], p, repr(e)[:120]); dropped.append(p); continue
        if not s: dropped.append(p); continue
        ok, why, m = gate(s)
        if not ok: dropped.append(p); log('gate', j['key'], p, why); continue
        rows.append({'source': j['source'], 'jur': 'eg', 'type': j.get('type') or 'book',
                     'title': j['title'], 'court': j.get('court'), 'source_url': j['source_url'],
                     'page': p, 'ocr': 'nuqta', 'file': os.path.basename(pdf), 'seq': p, 'text': s})
        total += 1
        if len(rows) >= SLICE:
            push(rows, j['key'], a, p); rows = []; a = p + 1
    if rows: push(rows, j['key'], a, todo[-1])
    if dropped:
        with open(f'{W}/repo/{OUT}/{j["key"]}-dropped.json', 'w', encoding='utf-8') as f:
            json.dump(dropped, f)
        git('add', f'{OUT}/{j["key"]}-dropped.json')
        git('commit', '-q', '-m', f'{j["key"]} dropped pages ({len(dropped)})', check=False)
        git('push', '-q', 'origin', 'HEAD:main', check=False)
    os.remove(pdf)
    log('doc done', j['key'], 'ocr rows', total, 'elapsed', round((time.time() - t0) / 60, 1), 'min')
log('shard', shard, 'finished, rows', total, 'minutes', round((time.time() - t0) / 60, 1))
