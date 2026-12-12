#!/usr/bin/env python3
"""Nuqta OCR runner for Al-Waseet (public source: archive.org item 9_20250410).
usage: runner.py VOL START END DEST [SLICE]
  DEST  = wip (backup under wip/) or incoming (loader path)
  SLICE = pages per pushed file (default 40)

Behaviour:
- resume: pages already present in the repo for this volume are skipped
- append-only: every SLICE pages the finished pages are pushed as their own file,
  so a job killed at the 6-hour cap loses at most SLICE pages
- a failed (empty) page or a page rejected by the quality gate never blocks the rest
  of the range: it goes into the -dropped.json sidecar next to the slice file
- the quality gate (gate.py) is applied here, same thresholds as the local producer
- final verification pass: every page of the range present exactly once, full schema,
  no empty text

Settings: 300 dpi render scaled to 2.4 MP, -c 8192, --image-max-tokens 4096, -n 2048, --jinja, temp 0.
Output rows pushed to a private repo with a token from the LAWVEC_PAT env var (never printed)."""
import os, re, sys, json, time, math, glob, base64, subprocess, urllib.parse
from PIL import Image, ImageStat
from gate import gate, strip_bidi
PDFS = {1: '1-نظرية-اللتزام-بوجه-عام-مصادر-الإلتزام (1).pdf',
        2: '2-نظرية-الإلتزام-بوجه-عام-الإثبات-آثار-الإلتزام.pdf',
        3: '3-نظرية-الإلتزام-بوجه-عام-الأوصاف-،-الحوالة-،-الإنقضاء.pdf'}
PROMPT = 'اقرأ النص في الصورة كما هو مكتوب.'
MTMD = 'llama.cpp/build/bin/llama-mtmd-cli'
MODEL = 'models/nuqta-ocr-0.8b-Q4_K_M.gguf'; MMPROJ = 'models/nuqta-ocr-0.8b-mmproj-f16.gguf'
REPO = 'elziny1186/lawvec-data-backup'
vol, a, b, dest = int(sys.argv[1]), int(sys.argv[2]), int(sys.argv[3]), sys.argv[4]
SLICE = int(sys.argv[5]) if len(sys.argv) > 5 else 40
if dest not in ('wip', 'incoming'): sys.exit('dest must be wip or incoming')
W = '/tmp/w'; os.makedirs(W, exist_ok=True)
OUT = f'incoming/ocr' if dest == 'incoming' else 'wip'
PREFIX = f'waseet-v{vol:02d}p1' if dest == 'incoming' else f'waseet-actions-v{vol:02d}p1'
def log(*x): print(time.strftime('%H:%M:%S'), *x, flush=True)

def git(*args, check=True):
    tok = os.environ['LAWVEC_PAT']
    hdr = 'Authorization: Basic ' + base64.b64encode(f'x-access-token:{tok}'.encode()).decode()
    r = subprocess.run(['git', '-c', f'http.extraheader={hdr}', *args], cwd=f'{W}/repo', capture_output=True, text=True)
    if check and r.returncode: print('GIT ERR', args[0], r.stderr.replace(tok, '***')[-300:], flush=True)
    return r

# repo (private data repo; token never printed)
if not os.path.exists(f'{W}/repo'):
    tok = os.environ['LAWVEC_PAT']
    hdr = 'Authorization: Basic ' + base64.b64encode(f'x-access-token:{tok}'.encode()).decode()
    r = subprocess.run(['git', '-c', f'http.extraheader={hdr}', 'clone', '-q', '--depth', '1', f'https://github.com/{REPO}.git', f'{W}/repo'], capture_output=True, text=True)
    if r.returncode: sys.exit('clone failed: ' + r.stderr.replace(tok, '***')[-200:])
subprocess.run(['git', 'config', 'user.email', 'ocr@actions'], cwd=f'{W}/repo'); subprocess.run(['git', 'config', 'user.name', 'nuqta-actions'], cwd=f'{W}/repo')

# pdf
pdf = f'{W}/v{vol}.pdf'
if not os.path.exists(pdf):
    url = 'https://archive.org/download/9_20250410/' + urllib.parse.quote(PDFS[vol])
    subprocess.run(['curl', '-sL', '--retry', '5', '-o', pdf, url], check=True)
npages = int(re.search(r'Pages:\s+(\d+)', subprocess.run(['pdfinfo', pdf], capture_output=True, text=True).stdout).group(1))
b = min(b, npages); log('pdf pages', npages, 'range', a, b, 'slice', SLICE)

def clean(t):
    t = re.sub(r'(?s) thinking.*?</think>', '', t).replace(' thinking', '').replace('</think>', '').strip()
    t = re.sub(r'^(\s*---+\s*\n)+', '', t).strip()
    return strip_bidi(t)   # bidi formatting marks are layout, not content (2026-12-12b)

def ocr(p):
    base = f'{W}/p{p}'
    subprocess.run(['pdftoppm', '-f', str(p), '-l', str(p), '-r', '300', '-png', pdf, base], check=True)
    png = [f'{W}/{f}' for f in os.listdir(W) if f.startswith(f'p{p}-') and f.endswith('.png')][0]
    im = Image.open(png).convert('RGB'); w, h = im.size; k = math.sqrt(2.4e6 / (w * h))
    if k < 1: im = im.resize((round(w * k), round(h * k)), Image.LANCZOS)
    im.save(png)
    def gen(n):
        o = subprocess.run([MTMD, '-m', MODEL, '--mmproj', MMPROJ, '--image', png, '--temp', '0', '-c', '8192', '--image-max-tokens', '4096', '-n', str(n), '--jinja', '-p', PROMPT], capture_output=True, timeout=3000)
        return clean(o.stdout.decode('utf-8', 'replace'))
    s = gen(2048)
    if len(s) >= 3800:  # near the output cap: rerun with a higher limit
        log('CAP? page', p, len(s)); s2 = gen(6144); s = s2 or s
    blank = False
    if not s:
        sd = ImageStat.Stat(Image.open(png).convert('L')).stddev[0]
        if sd < 8: blank = True
        else:
            log('FAILED-EMPTY page', p, 'sd', round(sd, 1)); s = None
    os.remove(png)
    return s, blank

def row(p, s):
    return {'source': 'archive.org', 'persona': 'sanhouri', 'jur': 'eg', 'type': 'book', 'title': f'الوسيط في شرح القانون المدني - ج{vol}', 'item': '9_20250410', 'volume': vol, 'part': 1, 'seq': vol,
            'source_url': 'https://archive.org/download/9_20250410/' + urllib.parse.quote(PDFS[vol]), 'page': p, 'ocr': 'nuqta', 'file': urllib.parse.quote(PDFS[vol]), 'text': s}

DEST_GLOBS = ([f'incoming/ocr/waseet-v{vol:02d}p1-*.jsonl'] if dest == 'incoming'
              else [f'wip/waseet-actions-v{vol:02d}p1-*.jsonl', f'wip/waseet-v{vol:02d}p1-*.jsonl'])

def existing_pages():
    """pages already pushed for this volume to THIS destination family.
    Scoped to the destination on purpose: pages sitting in wip/ must not stop the
    real incoming/ocr run from producing them, because the loader ignores wip/."""
    seen = set()
    for pat in DEST_GLOBS:
        for f in glob.glob(f'{W}/repo/' + pat):
            try:
                for line in open(f, encoding='utf-8'):
                    line = line.strip()
                    if line: seen.add(int(json.loads(line)['page']))
            except Exception as e:
                log('WARN unreadable', os.path.basename(f), e)
    return seen

def push(path, rows, dropped):
    fn = f'{W}/repo/{path}'
    side = re.sub(r'\.jsonl$', '-dropped.json', path)
    if os.path.exists(fn) or os.path.exists(f'{W}/repo/{side}'):   # never rewrite a pushed file
        path = path.replace('.jsonl', f'-retry{int(time.time())}.jsonl'); fn = f'{W}/repo/{path}'
        side = re.sub(r'\.jsonl$', '-dropped.json', path)
    os.makedirs(os.path.dirname(fn), exist_ok=True)
    if rows:
        with open(fn, 'w', encoding='utf-8') as f:
            for r in rows: f.write(json.dumps(r, ensure_ascii=False) + '\n')
    sf = f'{W}/repo/{side}'
    with open(sf, 'w', encoding='utf-8') as f:
        json.dump({'volume': vol, 'part': 1, 'seq': vol, 'file': PDFS[vol],
                   'dropped_count': len(dropped), 'pages': dropped}, f, ensure_ascii=False, indent=1)
    files = ([path] if rows else []) + [side]
    git('add', *files); git('commit', '-qm', f'nuqta actions v{vol:02d} {os.path.basename(path)}')
    for i in range(8):
        git('pull', '-q', '--rebase')
        r = git('push', '-q')
        if r.returncode == 0:
            git('fetch', '-q')
            rv = git('rev-list', '--count', '@{u}..HEAD')
            if rv.returncode == 0 and int(rv.stdout.strip() or 1) == 0:
                log('pushed+confirmed', path, git('rev-parse', '--short', 'HEAD').stdout.strip()); return path
        time.sleep(10 + 3 * i)
    log('PUSH FAILED', path); return None

seen = existing_pages()
if seen: log('resume: pages already in repo for vol', vol, len(seen))
rows, dropped = [], []
chunk_start = None
t0 = time.time(); done = 0; skipped = 0; pushed = []
def flush(last):
    global rows, dropped, chunk_start
    if not rows and not dropped: chunk_start = None; return
    start = chunk_start
    name = f'{OUT}/{PREFIX}-p{start}-{last}.jsonl'
    got = push(name, rows, dropped)
    if got: pushed.append(got)
    rows, dropped, chunk_start = [], [], None

for p in range(a, b + 1):
    if p in seen:
        skipped += 1; continue
    if chunk_start is None: chunk_start = p
    t = time.time()
    s, blank = ocr(p)
    if s is None:
        dropped.append({'volume': vol, 'part': 1, 'seq': vol, 'file': PDFS[vol], 'page': p, 'pdf_page': p,
                        'reason': 'failed_empty', 'excerpt': ''})
    elif s:
        ok, why, m = gate(s)
        if ok: rows.append(row(p, s))
        else:
            dropped.append({'volume': vol, 'part': 1, 'seq': vol, 'file': PDFS[vol], 'page': p, 'pdf_page': p,
                            'reason': why, 'excerpt': s[:120],
                            'metrics': {'arabic_ratio': round(m['arabic_ratio'], 4), 'short_token_ratio': round(m['short_ratio'], 4),
                                        'repeat_run_ratio': round(m['repeat_ratio'], 4), 'diacritic_ratio': round(m['diacritic_ratio'], 4),
                                        'rare_cp_ratio': round(m['rare_ratio'], 4), 'qmark_ratio': round(m['qmark_ratio'], 4), 'chars': m['chars']}})
    else:
        dropped.append({'volume': vol, 'part': 1, 'seq': vol, 'file': PDFS[vol], 'page': p, 'pdf_page': p,
                        'reason': 'blank_scan', 'excerpt': ''})
    done += 1
    log(f'page {p} {time.time()-t:.0f}s chars={len(s or "")} blank={blank} kept={len(rows)} dropped={len(dropped)}')
    if len(rows) + len(dropped) >= SLICE: flush(p)
flush(b)

total = time.time() - t0
log(f'DONE pages={done} skipped={skipped} total={total:.0f}s avg={total/max(done,1):.1f}s/page pushed={len(pushed)}')

# verification pass: every page of the range present exactly once, full schema, non-empty text
FIELDS = ('source', 'persona', 'jur', 'type', 'title', 'item', 'volume', 'part', 'seq', 'source_url', 'page', 'ocr', 'file', 'text')
git('pull', '-q', '--rebase')
seen2 = {}
bad = []
for f in [g for pat in DEST_GLOBS for g in sorted(glob.glob(f'{W}/repo/' + pat))]:
    if not f.endswith('.jsonl'): continue
    for line in open(f, encoding='utf-8'):
        line = line.strip()
        if not line: continue
        try: r = json.loads(line)
        except Exception: bad.append((os.path.basename(f), 'unparseable')); continue
        if any(k not in r for k in FIELDS): bad.append((os.path.basename(f), f'missing fields page {r.get("page")}'))
        if not str(r.get('text', '')).strip(): bad.append((os.path.basename(f), f'empty text page {r.get("page")}'))
        seen2[r['page']] = seen2.get(r['page'], 0) + 1
missing = [p for p in range(a, b + 1) if p not in seen2]
dupes = [p for p, c in seen2.items() if c > 1 and a <= p <= b]
log(f'VERIFY range={a}-{b} present={len([p for p in range(a,b+1) if p in seen2])} missing={len(missing)} duplicates={len(dupes)} schema_errors={len(bad)}')
if missing: log('VERIFY missing pages', missing[:50])
if dupes: log('VERIFY duplicate pages', sorted(dupes)[:50])
if bad: log('VERIFY schema errors', bad[:20])
log('VERIFY ' + ('OK' if not missing and not bad else 'ATTENTION'))
