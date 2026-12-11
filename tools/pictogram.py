"""pictogram.py -- convert between a driven waveform's digit code and its pictogram (notation.md, "Digit codes").

    python tools/pictogram.py 0545259505452595        a digit code: prints its pictogram
    python tools/pictogram.py "/-^-\\_v_"              a pictogram: prints its digit code
    python tools/pictogram.py --check                  the examples below, both ways

Digits, one per tick: 9 driven low (v), 4 driven high (^), 0-3 a ramp of power clock P0-P3 in this tick, 5-8 not driven.
A ramp digit d at tick t is a rising ramp (/) when (t - d) mod 4 = 0 and a falling ramp (\\) when it is 2; at any other
tick P<d> is flat, and the code is refused. An undriven tick is drawn at the level the node was left at, - after / or ^
and _ after \\ or v, the waveform being periodic; with no driven tick at all it is drawn as blank (unknown).

In Git Bash, an argument that starts with / is taken for a path and rewritten: run it as MSYS_NO_PATHCONV=1 python ...

The other way: / at tick t is the digit t mod 4, \\ at tick t is (t + 2) mod 4, ^ is 4, v is 9, and - _ and blank are 5.

Copyright 2026 Zettaflops LLC. Licensed under the Apache License, Version 2.0 (see LICENSE and NOTICE).
"""
import argparse
import sys

LEVEL_AFTER = {'/': '-', '^': '-', '\\': '_', 'v': '_'}


def to_pictogram(code: str) -> str:
    """the pictogram of a digit code"""
    glyphs = []
    for t, ch in enumerate(code):
        if not ch.isdigit():
            raise ValueError(f'tick {t}: {ch!r} is not a digit')
        d = int(ch)
        if d == 9:
            glyphs.append('v')
        elif d == 4:
            glyphs.append('^')
        elif d >= 5:
            glyphs.append(None)
        elif (t - d) % 4 == 0:
            glyphs.append('/')
        elif (t - d) % 4 == 2:
            glyphs.append('\\')
        else:
            raise ValueError(f'tick {t}: digit {d}, but P{d} is flat in tick {t} (it ramps at ticks {d} + 2k)')
    n = len(glyphs)
    out = []
    for t, g in enumerate(glyphs):
        if g is None:                                   # the level left by the last driven tick, periodically
            back = next((glyphs[(t - k) % n] for k in range(1, n + 1) if glyphs[(t - k) % n] is not None), None)
            g = LEVEL_AFTER.get(back, ' ')
        out.append(g)
    return ''.join(out)


def to_code(pic: str) -> str:
    """the digit code of a driven pictogram"""
    out = []
    for t, g in enumerate(pic):
        if g == '/':
            out.append(str(t % 4))
        elif g == '\\':
            out.append(str((t + 2) % 4))
        elif g == '^':
            out.append('4')
        elif g == 'v':
            out.append('9')
        elif g in '-_ ?':
            out.append('5')
        else:
            raise ValueError(f'tick {t}: {g!r} is not a glyph of a driven waveform (/ \\ ^ v - _ or blank)')
    return ''.join(out)


EXAMPLES = [('0545259505452595', '/-^-\\_v_/-^-\\_v_'),     # the S2LAL power clock P0, two periods
            ('0505', '/-\\_'), ('5151', '_/-\\'), ('2525', '\\_/-'), ('5353', '-\\_/'),      # the 2LAL clocks P0-P3
            ('4949', '^v^v')]


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    ap.add_argument('waveform', nargs='*', help='a digit code or a pictogram (quote it: \\ is a glyph)')
    ap.add_argument('--check', action='store_true', help='convert the examples both ways')
    a = ap.parse_args(argv)
    if a.check:
        bad = 0
        for code, pic in EXAMPLES:
            ok = to_pictogram(code) == pic and to_code(pic) == code
            bad += not ok
            print(f'{code:18s} {pic:18s} {"ok" if ok else "WRONG"}')
        return 1 if bad else 0
    rc = 0
    for w in a.waveform:
        try:
            if w.isdigit():
                p = to_pictogram(w)
                print(f'tick      {"".join(str(t % 10) for t in range(len(w)))}\ncode      {w}\npictogram {p}')
            else:
                c = to_code(w)
                print(f'tick      {"".join(str(t % 10) for t in range(len(w)))}\npictogram {w}\ncode      {c}')
        except ValueError as e:
            print(f'{w}: {e}')
            rc = 1
    return rc


if __name__ == '__main__':
    sys.exit(main())
