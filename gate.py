#!/usr/bin/env python3
# Quality gate for Nuqta OCR pages (Waseet). Thresholds fixed by the parent 2026-12-09.
# gate(text) -> (ok: bool, reason: str, metrics: dict)
import re, unicodedata

ARABIC_RANGES = ((0x0600, 0x06FF), (0x0750, 0x077F), (0x08A0, 0x08FF),
                 (0xFB50, 0xFDFF), (0xFE70, 0xFEFF))
DIACRITIC_RANGES = ((0x064B, 0x0652), (0x0670, 0x0670), (0x06D6, 0x06ED))
IGNORE_REPEAT = set(' .-\u0640\u061f?!0123456789\u0660\u0661\u0662\u0663\u0664\u0665\u0666\u0667\u0668\u0669')
QMARKS = set('\u061f?')

TH = dict(arabic_min=0.55, short_max=0.62, repeat_max=0.01,
          diacritic_max=0.05, rare_max=0.05, min_chars=20, qmark_max=0.60)


def _in(cp, ranges):
    return any(a <= cp <= b for a, b in ranges)


def _allowed(cp):
    if _in(cp, ARABIC_RANGES):
        return True
    if 0x20 <= cp <= 0x7E:            # ASCII printable
        return True
    if cp in (0x2018, 0x2019, 0x201C, 0x201D, 0x2013, 0x2014, 0x200C, 0x200D,
              0x200E, 0x200F, 0xFEFF, 0x00A0, 0x060C, 0x061B):
        return True
    return False


def metrics(text):
    nonws = [c for c in text if not c.isspace()]
    n = len(nonws) or 1
    arabic = sum(1 for c in nonws
                 if _in(ord(c), ARABIC_RANGES) and unicodedata.category(c).startswith('L'))
    diacritic = sum(1 for c in nonws if _in(ord(c), DIACRITIC_RANGES))
    rare = sum(1 for c in nonws if not _allowed(ord(c)))
    qmark = sum(1 for c in nonws if c in QMARKS)
    toks = [t for t in text.split() if t]
    short = sum(1 for t in toks if len(t) <= 2)
    rep = 0
    for m in re.finditer(r'(.)\1{3,}', text, re.S):
        # only runs of a letter count: a divider made of any symbol, digit or space is not garbage
        if unicodedata.category(m.group(1)).startswith('L'):
            rep += m.end() - m.start()
    return dict(chars=len(text), nonws=len(nonws),
                arabic_ratio=arabic / n, short_ratio=(short / len(toks) if toks else 1.0),
                repeat_ratio=rep / n, diacritic_ratio=diacritic / n, rare_ratio=rare / n,
                qmark_ratio=qmark / n)


def gate(text):
    m = metrics(text)
    if m['qmark_ratio'] > TH['qmark_max']:
        return False, 'fully_redacted', m
    if m['chars'] < TH['min_chars']:
        return False, 'too_short', m
    if m['arabic_ratio'] < TH['arabic_min']:
        return False, 'low_arabic', m
    if m['short_ratio'] > TH['short_max']:
        return False, 'short_tokens', m
    if m['repeat_ratio'] > TH['repeat_max']:
        return False, 'repeat_run', m
    if m['diacritic_ratio'] > TH['diacritic_max']:
        return False, 'diacritics', m
    if m['rare_ratio'] > TH['rare_max']:
        return False, 'rare_codepoints', m
    return True, 'ok', m
