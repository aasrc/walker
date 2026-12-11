"""check74181.py -- the 74181 ALU that walker read from a circuit, against the 74181's data sheet, on every input word.

    python tools/check74181.py out/TI74181_IP.v [--module TI74181]
    python tools/check74181.py --blif ../4LAL/benchmarks/blif/ti74181.blif      the published BLIF against the data sheet

The data sheet's function table, active-high data: S3..S0 select one of 16 functions; M = 1 gives the logic function
(F = !A, !(A|B), ...), M = 0 the arithmetic one, written in the table as two operands added with the carry (F = A plus B,
A minus 1 as A plus 1111, ...). CNb is the carry in, active low (CNb = 0 adds 1); CN4b the carry out, active low; AEB
(A = B) is F0 & F1 & F2 & F3. With the two operands u and v of the selected row, bit i propagates (p) if u_i | v_i and
generates (g) if u_i & v_i; the carry out is G | P & carry in, whatever M is, with P all four bits propagating and G a carry
generated in the block (g3 | p3 g2 | p3 p2 g1 | p3 p2 p1 g0). X and Y are the lookahead outputs P-bar and G-bar of the data
sheet's active-low reading (A, B and F read inverted), in which bit i propagates if !g_i and generates if !p_i.

Every output is compared on all 2^14 input words at once: each variable is a 16,384-bit integer, bit k its value in word
k. Names are matched as compare_blif.py does (case folded, underscores dropped, walker's i/o suffix taken off). Exit status
0 when all eight outputs agree.

Copyright 2026 Zettaflops LLC. Licensed under the Apache License, Version 2.0 (see LICENSE and NOTICE).
"""
import argparse
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from compare_blif import Fail, index, key, read_blif, read_modules, tokens, walker_conditions      # noqa: E402

INPUTS = ['S0', 'S1', 'S2', 'S3', 'A0', 'A1', 'A2', 'A3', 'B0', 'B1', 'B2', 'B3', 'M', 'CNb']
OUTPUTS = ['F0', 'F1', 'F2', 'F3', 'X', 'Y', 'CN4b', 'AEB']
WORDS = 1 << len(INPUTS)
MASK = (1 << WORDS) - 1

# The function table, active-high data: S (S3 S2 S1 S0 as a number) -> (logic function, (u, v): arithmetic F = u plus v
# plus carry). A and B are 4-bit numbers, ~ is the 4-bit complement, + | & are the data sheet's OR, AND written as such.
N = 15
TABLE = {
    0: (lambda a, b: ~a, lambda a, b: (a, 0)),                         # F = !A           | A
    1: (lambda a, b: ~(a | b), lambda a, b: (a | b, 0)),               # !(A+B)           | A+B
    2: (lambda a, b: ~a & b, lambda a, b: (a | ~b & N, 0)),            # !A B             | A+!B
    3: (lambda a, b: 0, lambda a, b: (N, 0)),                          # 0                | minus 1
    4: (lambda a, b: ~(a & b), lambda a, b: (a, a & ~b & N)),          # !(A B)           | A plus A!B
    5: (lambda a, b: ~b, lambda a, b: (a | b, a & ~b & N)),            # !B               | (A+B) plus A!B
    6: (lambda a, b: a ^ b, lambda a, b: (a, ~b & N)),                 # A xor B          | A minus B minus 1
    7: (lambda a, b: a & ~b, lambda a, b: (a & ~b & N, N)),            # A!B              | A!B minus 1
    8: (lambda a, b: ~a | b, lambda a, b: (a, a & b)),                 # !A+B             | A plus AB
    9: (lambda a, b: ~(a ^ b), lambda a, b: (a, b)),                   # !(A xor B)       | A plus B
    10: (lambda a, b: b, lambda a, b: (a | ~b & N, a & b)),            # B                | (A+!B) plus AB
    11: (lambda a, b: a & b, lambda a, b: (a & b, N)),                 # AB               | AB minus 1
    12: (lambda a, b: N, lambda a, b: (a, a)),                         # 1                | A plus A
    13: (lambda a, b: a | ~b, lambda a, b: (a | b, a)),                # A+!B             | (A+B) plus A
    14: (lambda a, b: a | b, lambda a, b: (a | ~b & N, a)),            # A+B              | (A+!B) plus A
    15: (lambda a, b: a, lambda a, b: (a, N)),                         # A                | A minus 1
}


def lookahead(p, g):
    """a carry generated in a 4-bit block: g3 | p3 g2 | p3 p2 g1 | p3 p2 p1 g0"""
    return (g >> 3 & 1) | (p >> 3 & g >> 2 & 1) | (p >> 3 & p >> 2 & g >> 1 & 1) | (p >> 3 & p >> 2 & p >> 1 & g & 1)


def datasheet():
    """{output: 16,384-bit integer} and {input: 16,384-bit integer}, word k having input i = bit i of k"""
    ins = {x: 0 for x in INPUTS}
    outs = {x: 0 for x in OUTPUTS}
    for k in range(WORDS):
        bit = {x: (k >> i) & 1 for i, x in enumerate(INPUTS)}
        s = bit['S0'] | bit['S1'] << 1 | bit['S2'] << 2 | bit['S3'] << 3
        a = bit['A0'] | bit['A1'] << 1 | bit['A2'] << 2 | bit['A3'] << 3
        b = bit['B0'] | bit['B1'] << 1 | bit['B2'] << 2 | bit['B3'] << 3
        carry = 1 - bit['CNb']
        logic, arith = TABLE[s]
        u, v = arith(a, b)
        if logic(a, b) & N != ~(u ^ v) & N:                              # the table's two columns agree, bit by bit
            raise AssertionError(f'function table row {s}: the logic and arithmetic columns disagree')
        f = (logic(a, b) & N) if bit['M'] else (u + v + carry) & N
        p, g = u | v, u & v
        P, G = int(p == N), lookahead(p, g)
        P_lo, G_lo = int(g == 0), lookahead(~g & N, ~p & N)            # the active-low reading
        val = {'F0': f & 1, 'F1': f >> 1 & 1, 'F2': f >> 2 & 1, 'F3': f >> 3 & 1, 'X': 1 - P_lo, 'Y': 1 - G_lo,
               'CN4b': 1 - (G | P & carry), 'AEB': int(f == N)}
        for x, y in val.items():
            outs[x] |= y << k
        for x, y in bit.items():
            ins[x] |= y << k
    return outs, ins


def evaluate(text, var):
    """walker's expression on every word: ! ~ & ^ | ( ) 1'b0 1'b1 and names, each a 16,384-bit integer"""
    toks = tokens(text)                         # only these operators: Python's + or >> would not be Verilog's one-bit
    if "1'bx" in toks:                          # arithmetic, so anything else is refused, not evaluated
        return None
    for t in toks:
        if re.match(r'[A-Za-z_]', t) and t not in var:
            raise Fail(f'{t}: not an input of the module')
    py = ' '.join('0' if t == "1'b0" else '_MASK' if t == "1'b1" else '~' if t == '!' else
                  f'v[{t!r}]' if re.match(r'[A-Za-z_]', t) else t for t in toks)
    try:                                        # Python's ~ & ^ | bind as Verilog's do
        return eval(py, {'__builtins__': {}}, {'v': var, '_MASK': MASK}) & MASK
    except (SyntaxError, TypeError) as e:       # tokens that do not make an expression: ( a & ), a b, ...
        raise Fail(f'cannot read the expression {text[:60]}: {e.msg if isinstance(e, SyntaxError) else e}')


def blif_values(path, ins):
    b_in, b_out, names = read_blif(path)
    val = {x: ins[next(y for y in INPUTS if key(y) == key(x))] for x in b_in}
    for o in b_out:
        stack = [o]
        while stack:
            x = stack[-1]
            if x in val:
                stack.pop()
                continue
            fanins, rows = names[x]
            todo = [y for y in fanins if y not in val]
            if todo:
                stack.extend(todo)
                continue
            f, onset = 0, True
            for cube, b in rows:
                onset = b == '1'
                c = MASK
                for y, ch in zip(fanins, cube):
                    if ch != '-':
                        c &= val[y] if ch == '1' else ~val[y] & MASK
                f |= c
            val[x] = f if onset else ~f & MASK
            stack.pop()
    return {o: val[o] for o in b_out}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    ap.add_argument('verilog', nargs='?', help="the .v file walker.py annotate wrote for a 74181")
    ap.add_argument('--module', help='the module (default: the one with all eight outputs)')
    ap.add_argument('--blif', help='check a BLIF of the 74181 instead')
    a = ap.parse_args(argv)
    want, ins = datasheet()
    if a.blif:
        try:                                            # the whole interface, one to one, before any evaluation:
            b_in, b_out, _ = read_blif(a.blif)          # an extra input (S_0 beside S0) must not share S0's values
            for names_, want_, what_ in ((b_in, INPUTS, 'inputs'), (b_out, OUTPUTS, 'outputs')):
                got_ = index(names_, where=f'{a.blif}: {what_} ')
                std = {key(y) for y in want_}
                if set(got_) != std:
                    raise Fail(f'{a.blif}: {what_} are not the 74181\'s {len(want_)}: '
                               f'extra {", ".join(got_[k] for k in sorted(set(got_) - std)) or "none"}; '
                               f'missing {", ".join(y for y in want_ if key(y) not in got_) or "none"}')
        except Fail as e:
            print(f'check74181: {e}')
            return 1
        got = blif_values(a.blif, ins)
        got = {next(o for o in OUTPUTS if key(o) == key(x)): f for x, f in got.items()}
        what = a.blif
    elif a.verilog:
        try:
            mods = read_modules(a.verilog)
        except (Fail, OSError) as e:
            print(f'check74181: {e}')
            return 1
        if a.module:
            if a.module not in mods:
                print(f'check74181: no module {a.module} in {a.verilog} (it has {", ".join(sorted(mods)[:6]) or "none"})')
                return 1
            name = a.module
        else:
            cand = [n for n, (_, outs, _) in mods.items() if {key(o) for o in OUTPUTS} <= {key(x, 'o') for x in outs}]
            if len(cand) != 1:
                print(f'check74181: {len(cand)} modules have all eight outputs; give --module')
                return 1
            name = cand[0]
        v_in, v_out, eqs = mods[name]
        try:                                            # two names folding to one would make the match ambiguous
            index(v_in, 'i', where=f'module {name}, inputs: ')
            index(v_out, 'o', where=f'module {name}, outputs: ')
        except Fail as e:
            print(f'check74181: {e}')
            return 1
        var = {}
        for x in v_in:
            m = [y for y in INPUTS if key(y) == key(x, 'i')]
            if not m:
                print(f'check74181: input {x} is not a 74181 input')
                return 1
            var[x] = ins[m[0]]
        got = {}
        try:
            for o in OUTPUTS:
                vo = next((x for x in v_out if key(x, 'o') == key(o)), None)
                got[o] = evaluate(eqs[vo], var) if vo in eqs else None
        except Fail as e:
            print(f'check74181: module {name}: {e}')
            return 1
        what = f'{a.verilog}, module {name}'
    else:
        ap.error('give a .v file or --blif')
    bad = 0
    print(f'{what}: the 74181 against its data sheet, on all {WORDS:,} input words')
    for o in OUTPUTS:
        f = got.get(o)
        if f is None:
            print(f'  {o:5s} not compared (no equation, or written as 1\'bx)')
            bad += 1
        elif f == want[o]:
            print(f'  {o:5s} the same')
        else:
            k = ((f ^ want[o]) & -(f ^ want[o])).bit_length() - 1
            word = ' '.join(f'{x}={(k >> i) & 1}' for i, x in enumerate(INPUTS))
            print(f'  {o:5s} DIFFERENT, e.g. where {word}')
            bad += 1
    print('all eight the same' if not bad else f'{bad} of 8 not the same')
    cond = walker_conditions(a.verilog, name) if not a.blif else []
    if cond:                                            # as compare_blif.py: the check is of the equations as written
        print(f'  note: walker wrote {name} with conditions, so "the same" holds for the equations as written,')
        print('  and they are the circuit only under these:')
        for x in cond:
            print('    ' + x)
    return 1 if bad else 0


if __name__ == '__main__':
    sys.exit(main())
