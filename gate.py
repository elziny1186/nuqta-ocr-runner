#!/usr/bin/env python3
# Quality gate for Nuqta OCR pages (Waseet). Thresholds fixed by the parent 2026-12-09.
#
# 2026-12-12, comparison fix only, no threshold moved (approved by the parent 16:37):
# harakat now count with their base letter in arabic_ratio, and the diacritics test counts
# only orphan marks, a mark with no Arabic letter before it, instead of every mark.
# Before this, fully voweled legal text was refused twice over: as low_arabic, because
# harakat are Unicode category Mn and so were left out of the Arabic numerator while still
# counting in the denominator, and as diacritics, because legitimate harakat read as damage.
# Measured on a voweled fiqh sentence: arabic_ratio 0.551 against a floor of 0.55, and
# diacritic_ratio 0.449 against a cap of 0.05. gate_legacy() keeps the old rules so the
# runner can log which pages the change recovers.
# gate(text) -> (ok: bool, reason: str, metrics: dict)
import re, unicodedata

ARABIC_RANGES = ((0x0600, 0x06FF), (0x0750, 0x077F), (0x08A0, 0x08FF),
                 (0xFB50, 0xFDFF), (0xFE70, 0xFEFF))
DIACRITIC_RANGES = ((0x064B, 0x0652), (0x0670, 0x0670), (0x06D6, 0x06ED))
IGNORE_REPEAT = set(' .-\u0640\u061f?!0123456789\u0660\u0661\u0662\u0663\u0664\u0665\u0666\u0667\u0668\u0669')
QMARKS = set('\u061f?')

# THE RULE: every change to this file's rules bumps GATE_VERSION, a threshold move as much as a
# comparison fix, and a bump is part of the change, not a follow-up. A refused page is settled
# in the runner under this stamp, so a page refused by an older rule stays refused until the
# stamp moves; without the bump a later fix cannot reach the pages it would recover, and the
# recovered count would silently stay at zero. Bumping makes those pages retryable again.
GATE_VERSION = '2026-12-12b'

TH = dict(arabic_min=0.55, short_max=0.62, repeat_max=0.01,
          diacritic_max=0.05, rare_max=0.05, min_chars=20, qmark_max=0.60)

# Bidi formatting marks are layout, not content: they say how to display a run of text and
# carry nothing to index. The PDF text layers these books came from are full of them
# (U+202A to U+202C on pages 290 and 517 of AAskZad-1163519 alone, 137 and 178 of them), so
# they are stripped before anything measures or stores the text.
BIDI_MARKS = dict.fromkeys(map(ord, '\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069'))


def strip_bidi(text):
    return text.translate(BIDI_MARKS)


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
    # 2026-12-12b, main approved 17:39: bullets and middots are a list, not damage. These books
    # use them as list markers and as the Symbol-font bullet the PDF text layer maps to a
    # private-use slot, so a page of lists could be refused for having bullets in it.
    if cp in (0x2022, 0x2023, 0x2043, 0x00B7, 0x25AA, 0x25AB, 0x25CF, 0x25CB):
        return True
    return False


def metrics(text):
    nonws = [c for c in text if not c.isspace()]
    n = len(nonws) or 1
    arabic = sum(1 for c in nonws
                 if _in(ord(c), ARABIC_RANGES) and unicodedata.category(c).startswith('L'))
    diacritic = sum(1 for c in nonws if _in(ord(c), DIACRITIC_RANGES))
    # an orphan mark is a mark with no Arabic letter immediately before it: that is damage,
    # where a mark sitting on its base letter is just a vowel
    # a run of marks on one base letter is normal (shadda then fatha), so look back past the
    # marks to the last base character before calling a mark an orphan
    orphan = 0
    base = ''
    for c in text:
        if c.isspace():
            base = ''          # a mark at the start of a word has no base letter
            continue
        if _in(ord(c), DIACRITIC_RANGES):
            if not (base and _in(ord(base), ARABIC_RANGES) and unicodedata.category(base).startswith('L')):
                orphan += 1
            continue
        base = c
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
                # harakat count with their base letter: a voweled page is Arabic, not damage
                arabic_ratio=(arabic + diacritic) / n,
                short_ratio=(short / len(toks) if toks else 1.0),
                repeat_ratio=rep / n,
                diacritic_ratio=orphan / n,
                rare_ratio=rare / n, qmark_ratio=qmark / n,
                arabic_letters=arabic, marks=diacritic, orphan_marks=orphan,
                legacy_arabic_ratio=arabic / n, legacy_diacritic_ratio=diacritic / n)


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


def gate_legacy(text):
    """The rules as they stood before 2026-12-12, kept only so the runner can say which
    pages the comparison fix recovered. Never used to decide whether to keep a row."""
    m = metrics(text)
    if m['qmark_ratio'] > TH['qmark_max']:
        return False, 'fully_redacted', m
    if m['chars'] < TH['min_chars']:
        return False, 'too_short', m
    if m['legacy_arabic_ratio'] < TH['arabic_min']:
        return False, 'low_arabic', m
    if m['short_ratio'] > TH['short_max']:
        return False, 'short_tokens', m
    if m['repeat_ratio'] > TH['repeat_max']:
        return False, 'repeat_run', m
    if m['legacy_diacritic_ratio'] > TH['diacritic_max']:
        return False, 'diacritics', m
    if m['rare_ratio'] > TH['rare_max']:
        return False, 'rare_codepoints', m
    return True, 'ok', m
