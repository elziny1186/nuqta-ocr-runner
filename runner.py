#!/usr/bin/env python3
"""Nuqta OCR runner for Al-Waseet (public source: archive.org item 9_20250410).
usage: runner.py VOL START END DEST   (DEST = wip | incoming)
Settings: 300 dpi render scaled to 2.4 MP, -c 8192, --image-max-tokens 4096, -n 2048, --jinja, temp 0.
Output rows pushed to a private repo with a token from the LAWVEC_PAT env var (never printed)."""
import os, re, sys, json, time, math, base64, subprocess, urllib.parse
from PIL import Image, ImageStat
PDFS = {1: '1-نظرية-اللتزام-بوجه-عام-مصادر-الإلتزام (1).pdf',
        2: '2-نظرية-الإلتزام-بوجه-عام-الإثبات-آثار-الإلتزام.pdf',
        3: '3-نظرية-الإلتزام-بوجه-عام-الأوصاف-،-الحوالة-،-الإنقضاء.pdf'}
PROMPT = 'اقرأ النص في الصورة كما هو مكتوب.'
MTMD = 'llama.cpp/build/bin/llama-mtmd-cli'
MODEL = 'models/nuqta-ocr-0.8b-Q4_K_M.gguf'; MMPROJ = 'models/nuqta-ocr-0.8b-mmproj-f16.gguf'
REPO = 'elziny1186/lawvec-data-backup'
vol, a, b, dest = int(sys.argv[1]), int(sys.argv[2]), int(sys.argv[3]), sys.argv[4]
W = '/tmp/w'; os.makedirs(W, exist_ok=True)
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
b = min(b, npages); log('pdf pages', npages, 'range', a, b)

def clean(t):
    t = re.sub(r'(?s)<think>.*?</think>', '', t).replace('<think>', '').replace('</think>', '').strip()
    return re.sub(r'^(\s*---+\s*\n)+', '', t).strip()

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

def push(path, rows):
    fn = f'{W}/repo/{path}'; os.makedirs(os.path.dirname(fn), exist_ok=True)
    with open(fn, 'w', encoding='utf-8') as f:
        for r in rows: f.write(json.dumps(r, ensure_ascii=False) + '\n')
    git('add', path); git('commit', '-qm', f'nuqta actions v{vol:02d} {os.path.basename(path)}')
    for i in range(8):
        git('pull', '-q', '--rebase')
        r = git('push', '-q')
        if r.returncode == 0:
            git('fetch', '-q')
            if int(git('rev-list', '--count', '@{u}..HEAD').stdout.strip() or 0) == 0:
                log('pushed+confirmed', path, git('rev-parse', '--short', 'HEAD').stdout.strip()); return True
        time.sleep(10 + 3 * i)
    log('PUSH FAILED', path); return False

rows = []; failed = []; t0 = time.time(); done = 0; lastflush = a - 1
for p in range(a, b + 1):
    t = time.time()
    s, blank = ocr(p)
    if s is None: failed.append(p)
    elif s: rows.append(row(p, s))
    done += 1; log(f'page {p} {time.time()-t:.0f}s chars={len(s or "")} blank={blank}')
    if dest == 'wip' and done % 40 == 0 and not failed:
        push(f'wip/waseet-actions-v{vol:02d}p1-p{lastflush+1}-{p}.jsonl', [r for r in rows if r['page'] > lastflush]); lastflush = p
total = time.time() - t0
log(f'DONE pages={done} total={total:.0f}s avg={total/max(done,1):.1f}s/page failed={failed}')
if not failed:
    path = (f'wip/waseet-actions-v{vol:02d}p1-p{a}-{b}.jsonl' if dest == 'wip' else f'incoming/ocr/waseet-v{vol:02d}p1-p{a}-{b}.jsonl')
    push(path, rows)
