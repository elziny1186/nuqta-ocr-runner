#!/usr/bin/env python3
"""runner2.py - one runner for every OCR source in the corpus.

usage: runner2.py JOB.json [SLICE]

The job file is a JSON list of job specs, each:
  {
    "id": "waseet-v04-a",
    "source": "waseet" | "memoranda" | "egyls" | "archive",
    "source_url": "...",            # direct PDF url, or archive.org download url
    "title": "...",
    "pages": "1-255" | [1,5,9],     # range string or explicit page list
    "volume": 4, "part": 1, "seq": 4,        # waseet only
    "persona": "sanhouri"|"khalifa",         # optional, per source default
    "item": "AAskZad-0178753",              # archive source only: the archive.org item
    "type": "book"|"memorandum"|"ruling",
    "dest": "incoming"
  }

Design notes:
- Resume is source-agnostic: a page is skipped when (source_url, page) is already present
  anywhere under incoming/, which is the loader's own point identity.
- Pages are pushed in slices of SLICE pages (default 40) so a job killed at the 6-hour cap
  loses at most one slice. Pushed files are never rewritten; a collision gets a -retry name.
- The quality gate and the -dropped.json sidecar are the same as the Waseet producer.
- A page that fails, is blank, or is rejected by the gate never blocks the rest of the job.
"""
import os, re, sys, json, time, math, glob, base64, subprocess, shutil, urllib.parse
from PIL import Image, ImageStat
from gate import gate, strip_bidi

MTMD = 'llama.cpp/build/bin/llama-mtmd-cli'
MODEL = 'models/nuqta-ocr-0.8b-Q4_K_M.gguf'; MMPROJ = 'models/nuqta-ocr-0.8b-mmproj-f16.gguf'
PROMPT = 'اقرأ النص في الصورة كما هو مكتوب.'
REPO = 'elziny1186/lawvec-data-backup'
W = '/tmp/w'; os.makedirs(W, exist_ok=True)
DEST_DIR = {'incoming': 'incoming/ocr', 'memoranda': 'incoming/memoranda', 'wip': 'wip'}
SLICE = int(sys.argv[2]) if len(sys.argv) > 2 else 40
jobs = json.load(open(sys.argv[1], encoding='utf-8'))
if isinstance(jobs, dict): jobs = jobs['jobs'] if 'jobs' in jobs else [jobs]
ONLY = sys.argv[3] if len(sys.argv) > 3 else None
if ONLY: jobs = [j for j in jobs if j['id'] == ONLY]
if not jobs: sys.exit('no jobs selected')

def units(spec):
    """A job spec may carry a docs list instead of a single document. Each document
    becomes its own unit with its own id and prefix, so slices, resume and verification
    stay per document while one runner pays the startup cost for a whole group."""
    if 'docs' not in spec:
        yield spec; return
    base = {k: v for k, v in spec.items() if k != 'docs'}
    for i, doc in enumerate(spec['docs'], 1):
        s = dict(base); s.update(doc)
        s['id'] = f"{spec['id']}-d{i}"
        if base.get('prefix'): s['prefix'] = f"{base['prefix']}-d{i}"
        yield s
FLAT = [u for job in jobs for u in units(job)]

def log(*x): print(time.strftime('%H:%M:%S'), *x, flush=True)

def git(*args, check=True):
    tok = os.environ['LAWVEC_PAT']
    hdr = 'Authorization: Basic ' + base64.b64encode(f'x-access-token:{tok}'.encode()).decode()
    r = subprocess.run(['git', '-c', f'http.extraheader={hdr}', *args], cwd=f'{W}/repo', capture_output=True, text=True)
    if check and r.returncode: print('GIT ERR', args[0], r.stderr.replace(tok, '***')[-300:], flush=True)
    return r

if not os.path.exists(f'{W}/repo'):
    tok = os.environ['LAWVEC_PAT']
    hdr = 'Authorization: Basic ' + base64.b64encode(f'x-access-token:{tok}'.encode()).decode()
    r = subprocess.run(['git', '-c', f'http.extraheader={hdr}', 'clone', '-q', '--depth', '1',
                        f'https://github.com/{REPO}.git', f'{W}/repo'], capture_output=True, text=True)
    if r.returncode: sys.exit('clone failed: ' + r.stderr.replace(tok, '***')[-200:])
subprocess.run(['git', 'config', 'user.email', 'ocr@actions'], cwd=f'{W}/repo')
subprocess.run(['git', 'config', 'user.name', 'nuqta-actions'], cwd=f'{W}/repo')

# ---------- resume: (source_url, page) across the whole incoming tree ----------
def existing_points():
    seen, docs = set(), set()
    for f in glob.glob(f'{W}/repo/incoming/**/*.jsonl', recursive=True):
        try:
            for line in open(f, encoding='utf-8'):
                line = line.strip()
                if not line: continue
                try: r = json.loads(line)
                except Exception: continue
                u = r.get('source_url')
                if not u: continue
                docs.add(u)
                try: seen.add((u, int(r.get('page'))))
                except (TypeError, ValueError): pass
        except Exception as e:
            log('WARN unreadable', os.path.basename(f), e)
    return seen, docs

# ---------- fetching ----------
def fetch_pdf(spec, path):
    if os.path.exists(path) and os.path.getsize(path) > 1000: return path
    url = spec['source_url']
    if spec['source'] == 'egyls' and not url.lower().endswith('.pdf'):
        # landing page -> direct PDF link (two-step source)
        html = subprocess.run(['curl', '-sL', '--max-time', '120', '-A', 'Mozilla/5.0', url],
                              capture_output=True, text=True).stdout
        m = re.findall(r'href="(https://egyls\.com/wp-content/uploads/[^"]*\.pdf)"', html)
        if not m: sys.exit(f"no PDF link on landing page {url}")
        url = m[0]; log('resolved pdf', url[-60:])
    # encode only when the URL still holds non-ASCII (raw Arabic filenames); an
    # already percent-encoded URL must be used exactly as served
    enc = url if all(ord(c) < 128 for c in url) else urllib.parse.quote(url, safe=':/')
    subprocess.run(['curl', '-sL', '--retry', '5', '--max-time', '600', '-o', path, enc], check=True)
    head = open(path, 'rb').read(5)
    if head[:4] != b'%PDF':
        sys.exit(f'not a pdf: {head!r} from {url}')
    return path

def page_numbers(spec):
    p = spec['pages']
    if isinstance(p, list): return [int(x) for x in p]
    m = re.fullmatch(r'(\d+)-(\d+)', str(p).strip())
    if not m: return [int(p)]
    return list(range(int(m.group(1)), int(m.group(2)) + 1))

def row_for(spec, page, text):
    s = spec['source']; url = spec['source_url']
    if s == 'waseet':
        return {'source': 'archive.org', 'persona': 'sanhouri', 'jur': 'eg', 'type': 'book',
                'title': spec['title'], 'item': '9_20250410', 'volume': spec['volume'],
                'part': spec.get('part', 1), 'seq': spec.get('seq', spec['volume']),
                'source_url': url, 'page': page, 'ocr': 'nuqta',
                'file': urllib.parse.quote(os.path.basename(urllib.parse.unquote(url))), 'text': text}
    if s == 'memoranda':
        return {'source': 'hamdykhalifa', 'persona': 'khalifa', 'jur': 'eg', 'type': 'memorandum',
                'ocr': 'nuqta', 'file': os.path.basename(url), 'title': spec['title'],
                'source_url': url, 'page': page, 'text': text}
    if s == 'egyls':
        row = {'source': 'egyls'}
        if spec.get('persona'): row['persona'] = spec['persona']
        row.update({'jur': 'eg', 'type': spec.get('type', 'book'), 'title': spec['title'],
                    'source_url': url, 'file': os.path.basename(url), 'page': page,
                    'ocr': 'nuqta', 'text': text})
        return row
    if s == 'archive':
        # any archive.org item: the row says archive.org and names the item, so provenance is
        # the item itself and never a vendor of ours. Same field order as the waseet rows.
        row = {'source': 'archive.org'}
        if spec.get('persona'): row['persona'] = spec['persona']
        row.update({'jur': spec.get('jur', 'eg'), 'type': spec.get('type', 'book'),
                    'title': spec['title']})
        if spec.get('item'): row['item'] = spec['item']
        if spec.get('volume') is not None: row['volume'] = spec['volume']
        if spec.get('part') is not None: row['part'] = spec['part']
        row.update({'source_url': url, 'file': os.path.basename(url), 'page': page,
                    'ocr': 'nuqta', 'text': text})
        return row
    raise SystemExit('unknown source ' + s)

def clean(t):
    t = re.sub(r'(?s) thinking.*?</think>', '', t).replace(' thinking', '').replace('</think>', '').strip()
    t = re.sub(r'^(\s*---+\s*\n)+', '', t).strip()
    return strip_bidi(t)   # bidi formatting marks are layout, not content (2026-12-12b)

def ocr(pdf, p, tag):
    base = f'{W}/{tag}-p{p}'
    png = None
    try:
        subprocess.run(['pdftoppm', '-f', str(p), '-l', str(p), '-r', '300', '-png', pdf, base],
                       check=True, timeout=600)
        png = [f'{W}/{f}' for f in os.listdir(W) if f.startswith(f'{tag}-p{p}-') and f.endswith('.png')][0]
        im = Image.open(png).convert('RGB'); w, h = im.size; k = math.sqrt(2.4e6 / (w * h))
        if k < 1: im = im.resize((round(w * k), round(h * k)), Image.LANCZOS)
        im.save(png)
        def gen(n):
            o = subprocess.run([MTMD, '-m', MODEL, '--mmproj', MMPROJ, '--image', png, '--temp', '0',
                                '-c', '8192', '--image-max-tokens', '4096', '-n', str(n), '--jinja', '-p', PROMPT],
                               capture_output=True, timeout=1200)
            return clean(o.stdout.decode('utf-8', 'replace'))
        s = gen(2048)
        if len(s) >= 3800:
            log('CAP? page', p, len(s)); s = gen(6144) or s
        blank = False
        if not s:
            sd = ImageStat.Stat(Image.open(png).convert('L')).stddev[0]
            if sd < 8: blank = True
            else: log('FAILED-EMPTY page', p, 'sd', round(sd, 1)); s = None
        return s, blank
    finally:
        # a page that times out or errors must never leave its PNG behind: leaked PNGs
        # are what fills the runner disk on a long job.
        for f in glob.glob(f'{W}/{tag}-p{p}-*.png'):
            try: os.remove(f)
            except OSError: pass

def push(path, rows, dropped, note=None):
    fn = f'{W}/repo/{path}'
    side = re.sub(r'\.jsonl$', '-dropped.json', path)
    if os.path.exists(fn) or os.path.exists(f'{W}/repo/{side}'):
        path = path.replace('.jsonl', f'-retry{int(time.time())}.jsonl'); fn = f'{W}/repo/{path}'
        side = re.sub(r'\.jsonl$', '-dropped.json', path)
    os.makedirs(os.path.dirname(fn), exist_ok=True)
    if rows:
        with open(fn, 'w', encoding='utf-8') as f:
            for r in rows: f.write(json.dumps(r, ensure_ascii=False) + '\n')
    with open(f'{W}/repo/{side}', 'w', encoding='utf-8') as f:
        meta = {'dropped_count': len(dropped), 'pages': dropped}
        if note: meta['note'] = note
        json.dump(meta, f, ensure_ascii=False, indent=1)
    files = ([path] if rows else []) + [side]
    git('add', *files); git('commit', '-qm', f'ocr {os.path.basename(path)}')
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

seen, docs = existing_points()
log('resume index', len(seen), 'points,', len(docs), 'documents')
def disk_report(tag):
    try:
        u = shutil.disk_usage(W)
        du = subprocess.run(['du', '-sh', W], capture_output=True, text=True).stdout.strip()
        log(f'DISK {tag} free={u.free/1e9:.1f}G used={u.used/1e9:.1f}G wdir={du}')
    except Exception as e:
        log('DISK probe failed', e)
disk_report('start')

for spec in FLAT:
    jid = spec['id']
    pages = page_numbers(spec)
    todo = [p for p in pages if (spec['source_url'], p) not in seen]
    log(f'== {jid} pages={len(pages)} todo={len(todo)}')
    if not todo:
        log('nothing to do for', jid); continue
    pdf = fetch_pdf(spec, f"{W}/{jid}.pdf")
    outdir = DEST_DIR[spec.get('dest', 'incoming')]
    prefix = spec.get('prefix') or re.sub(r'[^a-z0-9-]+', '-', jid.lower())
    rows, dropped, chunk_start = [], [], None
    t0 = time.time(); done = 0; pushed = []
    def flush(last):
        global rows, dropped, chunk_start
        if not rows and not dropped: chunk_start = None; return
        name = f'{outdir}/{prefix}-p{chunk_start}-{last}.jsonl'
        got = push(name, rows, dropped, spec.get('note'))
        if got: pushed.append(got)
        rows, dropped, chunk_start = [], [], None
    for p in todo:
        if chunk_start is None: chunk_start = p
        t = time.time()
        try:
            s, blank = ocr(pdf, p, jid)
        except Exception as e:
            log('PAGE ERROR', p, type(e).__name__, str(e)[:120]); s, blank = None, False
            if type(e).__name__ in ('TimeoutExpired', 'ReadTimeout'):
                dropped.append({'page': p, 'pdf_page': p, 'reason': 'timeout', 'excerpt': ''})
                done += 1; log(f'page {p} TIMEOUT')
                if len(rows) + len(dropped) >= SLICE: flush(p)
        if done % 25 == 0:
            free = shutil.disk_usage(W).free / 1e9
            log(f'DISK free={free:.1f}G')
            if free < 2.0:
                for f in glob.glob(f'{W}/*.png'): os.remove(f)
                log('DISK LOW, cleared stray pngs')
                continue
        if s is None:
            dropped.append({'page': p, 'pdf_page': p, 'reason': 'failed_empty', 'excerpt': ''})
        elif s:
            ok, why, m = gate(s)
            if ok: rows.append(row_for(spec, p, s))
            else:
                dropped.append({'page': p, 'pdf_page': p, 'reason': why, 'excerpt': s[:120],
                                'metrics': {k: round(v, 4) for k, v in m.items()}})
        else:
            dropped.append({'page': p, 'pdf_page': p, 'reason': 'blank_scan', 'excerpt': ''})
        done += 1
        log(f'page {p} {time.time()-t:.0f}s chars={len(s or "")} kept={len(rows)} dropped={len(dropped)}')
        if len(rows) + len(dropped) >= SLICE: flush(p)
        if done % 25 == 0:
            free = shutil.disk_usage(W).free / 1e9
            log(f'DISK free={free:.1f}G')
            if free < 2.0:
                for f in glob.glob(f'{W}/*.png'): os.remove(f)
                log('DISK LOW, cleared stray pngs')
    flush(todo[-1])
    disk_report(f'after {jid}')
    log(f'DONE {jid} pages={done} {time.time()-t0:.0f}s avg={(time.time()-t0)/max(done,1):.1f}s/page pushed={len(pushed)}')
    for r in rows: seen.add((spec['source_url'], r['page']))

# ---------- verification over everything this job file touched ----------
git('pull', '-q', '--rebase')
seen2 = {}
FIELDS = ('source', 'jur', 'type', 'title', 'source_url', 'page', 'text')
bad = []
for f in glob.glob(f'{W}/repo/incoming/**/*.jsonl', recursive=True):
    for line in open(f, encoding='utf-8'):
        line = line.strip()
        if not line: continue
        try: r = json.loads(line)
        except Exception: bad.append((os.path.basename(f), 'unparseable')); continue
        if any(k not in r for k in FIELDS): bad.append((os.path.basename(f), f'missing fields page {r.get("page")}'))
        if not str(r.get('text', '')).strip(): bad.append((os.path.basename(f), f'empty text page {r.get("page")}'))
        seen2[(r.get('source_url'), r.get('page'))] = seen2.get((r.get('source_url'), r.get('page')), 0) + 1
for spec in FLAT:
    miss = [p for p in page_numbers(spec) if (spec['source_url'], p) not in seen2]
    log(f"VERIFY {spec['id']} expected={len(page_numbers(spec))} missing={len(miss)} {miss[:20]}")
log('VERIFY schema_errors', len(bad), bad[:10])
