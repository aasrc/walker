"""compare_blif.py -- compare the Verilog walker wrote for a circuit with the BLIF it was made from, as functions.

    python tools/compare_blif.py out/O64_K6_IP.v ../4LAL/benchmarks/blif/o64.blif
    python tools/compare_blif.py out/TI74181_IP.v ../4LAL/benchmarks/blif/ti74181.blif
    python tools/compare_blif.py out/TI74181_IP.v ../4LAL/benchmarks/blif/ti74181.blif --yosys

The BLIF (a combinational .model: .inputs, .outputs, .names; .exdc don't cares, other directives, a net two .names
drive, a net neither an input nor driven, and a loop are refused) and one module of the .v file (walker's assign statements:
! ~ & ^ | and parentheses, 1'b0 and 1'b1) are both turned into binary decision diagrams over the same input variables,
in one manager. Two functions are equal exactly when their diagrams are the same node, so each comparison covers every
input word at once. An output that differs is reported with the inputs that decide one word on which the two disagree
(or as differing on every input word, when no input decides it).

Names are matched after folding case and dropping underscores, with walker's role suffix taken off: the BLIF's i_5_ is
walker's i5i (input), o_0_ is o0o (output), CNb is cnbi, AEB is aebo. Outputs of the module that the BLIF does not have
(inputs carried through, a circuit's own intermediate lines) are counted, not compared; an output walker wrote as 1'bx
(a function too large to print) is reported as not compared. The module is the one whose outputs include every BLIF
output, or the one --module names (a regular expression, matched whole). Two names on one side that fold to the same name
(y_1 and y1) are refused, since the match would be ambiguous, and so is a module that is not walker's: anything but
assign statements, one output assigned twice, a right-hand side that reads a name other than an input of the module or
uses an operator other than these, a vector port, a compiler directive or a string. Comments are removed in one pass from
the left, as Verilog reads them.

The variables are ordered as a depth-first search from the BLIF's outputs through its .names meets its inputs, so inputs
that meet in a gate sit together; without that, a function such as o64 (the OR of 65 products of input pairs k and k+64)
needs about 2^64 nodes. --max-nodes stops the run if the diagrams grow past a size (default 5,000,000 nodes).

--yosys proves the compared outputs a second, independent way: Yosys (yosys or yowasp-yosys on the PATH) reads the BLIF,
the module's own text from the .v file (its header and the compared outputs' assign statements, character for
character, comments included; the rest blanked) and a miter joining the module to the BLIF on the compared outputs, and
its SAT solver proves the miter's trigger always 0. The files are written to a folder beside the .v
(out/TI74181_IP_yosys/), where Yosys runs.

Exit status 0 when every BLIF output is compared and equal (and, with --yosys, Yosys proves it), 1 otherwise.

Copyright 2026 Zettaflops LLC. Licensed under the Apache License, Version 2.0 (see LICENSE and NOTICE).
"""
import argparse
import os
import re
import shutil
import subprocess
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))
import bdd                                                          # noqa: E402


class Fail(Exception):
    pass


def key(name, suffix=''):
    """a name folded for matching: lower case, no underscores, walker's role suffix (i or o) taken off"""
    s = name.lower().replace('_', '')
    return s[:-1] if suffix and s.endswith(suffix) and len(s) > 1 else s


def index(names, suffix='', where=''):
    """{folded name: name}, refusing two names that fold to one (y_1 and y1), which would make the matching ambiguous"""
    out = {}
    for x in names:
        k = key(x, suffix)
        if k in out:
            raise Fail(f'{where}{out[k]} and {x} are the same name once case, underscores and the role suffix are '
                       'dropped; rename one, the match would be ambiguous')
        out[k] = x
    return out


# ------------------------------------------------------------------------------------------------------------------- BLIF

def read_blif(path):
    """(inputs, outputs, {net: (fanins, [(cube, bit)])}) of the first .model"""
    lines, cur = [], ''
    for raw in open(path, encoding='utf-8', errors='replace'):
        line = raw.split('#', 1)[0].rstrip()
        if line.endswith('\\'):
            cur += line[:-1] + ' '
            continue
        cur += line
        if cur.strip():
            lines.append(cur.strip())
        cur = ''
    inputs, outputs, names, block, models = [], [], {}, None, 0
    for line in lines:
        if line.startswith('.'):
            word = line.split()
            d = word[0]
            block = None
            if d == '.model':
                models += 1
                if models > 1:
                    break
            elif d == '.inputs':
                inputs += word[1:]
            elif d == '.outputs':
                outputs += word[1:]
            elif d == '.names':
                if len(word) < 2:
                    raise Fail(f'{path}: .names with no output')
                if word[-1] in names:                   # two drivers: the BLIF gives the net no one function
                    raise Fail(f'{path}: {word[-1]} is the output of two .names')
                block = names[word[-1]] = (word[1:-1], [])
            elif d == '.end':
                break
            elif d == '.exdc':                          # a don't-care network: the function would not be the cover's
                raise Fail(f'{path}: .exdc (external don\'t cares): this reader compares completely specified '
                           'functions and does not read them')
            else:                                       # .latch, .subckt, .gate, ... and anything else
                raise Fail(f'{path}: {d}: this reader reads .model, .inputs, .outputs, .names and .end only '
                           '(combinational BLIF)')
            continue
        if block is None:
            raise Fail(f'{path}: a cover row outside a .names block: {line}')
        fanins, rows = block
        part = line.split()
        if not fanins and len(part) == 1:
            row = ('', part[0])
        elif len(part) == 2 and len(part[0]) == len(fanins):
            row = (part[0], part[1])
        else:
            raise Fail(f'{path}: a cover row that does not fit .names {" ".join(fanins)}: {line}')
        if set(row[0]) - set('01-') or row[1] not in ('0', '1'):
            raise Fail(f'{path}: a cover row with a character other than 0, 1 and - (inputs) or 0 and 1 (output): {line}')
        if rows and rows[0][1] != row[1]:
            raise Fail(f'{path}: .names {" ".join(fanins)}: rows for both output values (a cover gives one): {line}')
        rows.append(row)
    for what, xs in (('input', inputs), ('output', outputs)):
        twice = sorted({x for x in xs if xs.count(x) > 1})
        if twice:
            raise Fail(f'{path}: {", ".join(twice[:4])} listed twice as an {what}')
    driven = [x for x in names if x in inputs]
    if driven:
        raise Fail(f'{path}: {", ".join(driven[:4])}: an input that a .names also drives')
    known = set(inputs) | set(names)
    loose = sorted({y for x, (fanins, _) in names.items() for y in fanins if y not in known} |
                   {x for x in outputs if x not in known})
    if loose:
        raise Fail(f'{path}: {", ".join(loose[:4])}: neither an input nor the output of a .names')
    state = {}                                          # a loop through .names: no combinational function
    for top in names:
        stack = [(top, iter(names[top][0]))]
        state[top] = 1
        while stack:
            x, it = stack[-1]
            y = next(it, None)
            if y is None:
                state[x] = 2
                stack.pop()
            elif y in names and state.get(y) == 1:
                raise Fail(f'{path}: a loop through {y}: only combinational BLIF is read')
            elif y in names and y not in state:
                state[y] = 1
                stack.append((y, iter(names[y][0])))
    return inputs, outputs, names


def dfs_inputs(inputs, outputs, names):
    """the inputs in the order a depth-first search from the outputs meets them"""
    order, seen = [], set()
    is_input = set(inputs)
    for o in outputs:
        stack = [o]
        while stack:
            x = stack.pop()
            if x in seen:
                continue
            seen.add(x)
            if x in is_input:
                order.append(x)
            elif x in names:
                stack.extend(reversed(names[x][0]))
    return order + [x for x in inputs if x not in seen]


def blif_functions(m, inputs, outputs, names, var, most):
    """{BLIF output: BDD}, var {BLIF input: BDD variable}"""
    val = dict(var)
    for o in outputs:
        stack = [(o, False)]
        while stack:
            x, ready = stack.pop()
            if x in val:
                continue
            if x not in names:
                raise Fail(f'BLIF: {x} is neither an input nor the output of a .names')
            fanins, rows = names[x]
            if not ready:
                stack.append((x, True))
                stack.extend((y, False) for y in fanins if y not in val)
                continue
            f, onset = 0, True
            for cube, bit in rows:
                onset = bit == '1'
                c = 1
                for y, b in zip(fanins, cube):
                    if b != '-':
                        c = m.and_(c, val[y] if b == '1' else m.not_(val[y]))
                f = m.or_(f, c)
            val[x] = f if onset else m.not_(f)
            if m.size() > most:
                raise Fail(f'more than {most} BDD nodes while reading the BLIF (at {x}); try --max-nodes')
    return {o: val[o] for o in outputs}


# ---------------------------------------------------------------------------------------------------------------- Verilog

COMMENT = re.compile(r'//[^\n]*|/\*.*?\*/|/\*|"', re.S)


MODULE = re.compile(r'\bmodule\s+(\w+)\s*\((.*?)\)\s*;(.*?)\bendmodule', re.S)


def strip_comments(text, path):
    """the text with each comment made spaces (its newlines kept, so every other character stays where it was), read in
    one pass from the left as Verilog reads it: a /* inside a // comment, or a // inside a /* */ comment, is part of that
    comment. A string, or a /* with no */, is refused."""
    def one(c):
        if c.group(0) == '"':
            raise Fail(f'{path}: a string ("...): walker writes none, and this reader does not read them')
        if c.group(0) == '/*':
            raise Fail(f'{path}: a /* comment with no */')
        return ''.join('\n' if ch == '\n' else ' ' for ch in c.group(0))
    return COMMENT.sub(one, text)


def verbatim_cut(path, name, keep):
    """the .v file's text with everything blanked (made spaces, newlines kept) but module `name`'s header, its endmodule
    and its assign statements to the outputs in `keep`: what is left is the file's own characters, comments included,
    for Yosys to read itself. (A file's other assignments can be too long for a Yosys built for WebAssembly to parse.)
    The module and its statements are found as read_modules finds them (strip_comments keeps every character where it
    was); statements end at a ; outside comments, and a comment never spans two, since it would hide the ; between them."""
    raw = open(path, encoding='utf-8').read()
    text = strip_comments(raw, path)
    out = ['\n' if ch == '\n' else ' ' for ch in raw]
    kept = [False] * len(raw)

    def show(a, b):
        out[a:b] = raw[a:b]
        kept[a:b] = [True] * (b - a)
    m = next(x for x in MODULE.finditer(text) if x.group(1) == name)
    show(m.start(), m.start(3))
    for st in re.finditer(r'[^;]*;', m.group(3)):
        a = re.match(r'\s*assign\s+(\w+)\s*=', st.group(0))
        if a and a.group(1) in keep:
            show(m.start(3) + st.start(), m.start(3) + st.end())
    show(m.end(3), m.end())
    res, line = [], []                          # blanked characters at a line's end are dropped (lines stay put);
    for ch, k in zip(out, kept):                # kept ones, trailing spaces in a comment included, are not
        if ch == '\n':
            while line and not line[-1][1]:
                line.pop()
            res.append(''.join(c for c, _ in line))
            line = []
        else:
            line.append((ch, k))
    while line and not line[-1][1]:
        line.pop()
    res.append(''.join(c for c, _ in line))
    return '\n'.join(res)


def read_modules(path):
    """{module: (inputs, outputs, {output: expression text})} from walker's .v

    A module's body must be what walker writes: assign statements only, each to an output of the module, at most one per
    output. Anything else (a second assignment to one output, which Verilog resolves to x where the two differ; an
    assignment to a name that is no output; a wire, always block or instance) is refused, since the comparison would not
    be of the module as Verilog reads it. The ports must be declared in the header as walker writes them, `input a, b,
    output y`: one-bit names only (a vector `[1:0] a` is refused, not read as one bit). Compiler directives (`ifdef,
    `define, ...), text outside the modules and two modules of one name are refused: each could make the module compared
    differ from the module Verilog reads."""
    text = strip_comments(open(path, encoding='utf-8').read(), path)
    d = re.search(r'`\s*(\w*)', text)
    if d:
        raise Fail(f'{path}: compiler directive `{d.group(1)}: walker writes none, and this reader does not read them')
    mods, rest = {}, text
    for m in MODULE.finditer(text):
        rest = rest.replace(m.group(0), ' ', 1)
        name = m.group(1)
        if name in mods:
            raise Fail(f'{path}: module {name} is defined twice')
        ins, outs, role = [], [], None
        for part in (m.group(2).split(',') if m.group(2).strip() else []):
            w = part.split()
            if w and w[0] in ('input', 'output'):
                role, w = w[0], w[1:]
            if role is None or len(w) != 1 or not re.fullmatch(r'[A-Za-z_]\w*', w[0]):
                raise Fail(f'{path}: module {name}: port "{" ".join(part.split())}" is not declared as walker writes '
                           'ports (input a, b, output y: one-bit names in the header)')
            (ins if role == 'input' else outs).append(w[0])
        eqs = {}
        stmts = m.group(3).split(';')
        if stmts[-1].strip():                           # every statement ends in ;  (Verilog stops at endmodule)
            raise Fail(f'{path}: module {name}: "{" ".join(stmts[-1].split())[:60]}" has no ; before endmodule')
        for stmt in stmts:
            if not stmt.strip():
                continue
            a = re.fullmatch(r'\s*assign\s+(\w+)\s*=\s*(.*?)\s*', stmt, re.S)
            if not a:
                raise Fail(f'{path}: module {name}: "{" ".join(stmt.split())[:60]}" is not an assign statement '
                           '(walker writes only assign statements; this reader reads nothing else)')
            if a.group(1) not in outs:
                raise Fail(f'{path}: module {name}: assign to {a.group(1)}, which is not an output of the module')
            if a.group(1) in eqs:
                raise Fail(f'{path}: module {name}: {a.group(1)} is assigned twice (two drivers: Verilog gives x '
                           'where they differ)')
            try:
                toks = tokens(a.group(2))
            except Fail as e:
                raise Fail(f'{path}: module {name}: {a.group(1)}: {e}')
            for t in toks:                              # inputs only, so the same text is the same function of the
                if re.match(r'[A-Za-z_]', t) and t not in ins:     # inputs, in any module that has them
                    raise Fail(f'{path}: module {name}: {a.group(1)} reads {t}, which is not an input of the module '
                               "(walker's assignments read the module's inputs only)")
            eqs[a.group(1)] = a.group(2)
        mods[name] = (ins, outs, eqs)
    if rest.strip():
        raise Fail(f'{path}: "{" ".join(rest.split())[:60]}" is outside any module ... endmodule')
    return mods


def walker_conditions(path, module):
    """the '// walker:' comment walker wrote above the module: the conditions under which its assignments are the circuit
    (a proof of the assignments says nothing about them), as a list of lines; [] when there is none"""
    lines = open(path, encoding='utf-8').read().splitlines()
    for i, ln in enumerate(lines):
        if re.match(rf'\s*module\s+{re.escape(module)}\b', ln):
            j = i
            while j > 0 and lines[j - 1].startswith('//'):
                j -= 1
            block = [x[2:].strip() for x in lines[j:i]]
            k = next((n for n, x in enumerate(block) if x.startswith('walker:')), None)
            return block[k:] if k is not None else []
    return []


TOKEN = re.compile(r"\s*(1'b[01x]|[A-Za-z_][A-Za-z0-9_$]*|\^~|~\^|~&|~\||&&|\|\||[!~&|^()])")
TWO = {'^~': 'XNOR', '~^': 'XNOR', '~&': 'NAND reduction', '~|': 'NOR reduction', '&&': 'logical AND',
       '||': 'logical OR'}


def tokens(text):
    """the tokens of walker's expression: ! ~ & ^ | ( ) 1'b0 1'b1 1'bx and names; anything else (+, >>, ?:, a vector) is
    refused, since every tool here reads walker's expressions as these operators on one-bit names. Verilog's two-character
    operators are read as Verilog reads them, as one token (^~ is XNOR, not ^ and ~), and refused."""
    toks, pos = [], 0
    while pos < len(text):
        t = TOKEN.match(text, pos)
        if not t:
            if text[pos:].strip() == '':
                break
            raise Fail(f'cannot read the expression at: {text[pos:pos + 40]} (walker writes ! ~ & ^ | parentheses, '
                       "1'b0, 1'b1 and names)")
        if t.group(1) in TWO:
            raise Fail(f'{t.group(1)} ({TWO[t.group(1)]}) at: {text[t.start(1):t.start(1) + 40]}: walker writes ! ~ & ^ | '
                       "parentheses, 1'b0, 1'b1 and names, and this reader reads nothing else")
        toks.append(t.group(1))
        pos = t.end()
    return toks


def parse(m, text, var):
    """a BDD for walker's expression, or None for 1'bx; var {Verilog name: BDD}"""
    toks = tokens(text)
    if "1'bx" in toks:
        return None
    i = 0

    def peek():
        return toks[i] if i < len(toks) else None

    def take():
        nonlocal i
        i += 1
        return toks[i - 1]

    def binary(level):                          # Verilog precedence: & above ^ above |
        ops = ['|', '^', '&']
        if level == 3:
            return unary()
        f = binary(level + 1)
        while peek() == ops[level]:
            take()
            g = binary(level + 1)
            f = m.or_(f, g) if level == 0 else m.xor(f, g) if level == 1 else m.and_(f, g)
        return f

    def unary():
        t = take()
        if t in ('!', '~'):
            return m.not_(unary())
        if t == '(':
            f = binary(0)
            if take() != ')':
                raise Fail('unbalanced parentheses')
            return f
        if t == "1'b0":
            return 0
        if t == "1'b1":
            return 1
        if t in var:
            return var[t]
        raise Fail(f'{t}: not an input of the module')
    f = binary(0)
    if i != len(toks):
        raise Fail(f'unexpected {toks[i]}')
    return f


# ------------------------------------------------------------------------------------------------------------------ Yosys

KEYWORDS = set("""always and assign automatic begin buf bufif0 bufif1 case casex casez cell cmos config deassign default
defparam design disable edge else end endcase endconfig endfunction endgenerate endmodule endprimitive endspecify endtable
endtask event for force forever fork function generate genvar highz0 highz1 if ifnone incdir include initial inout input
instance integer join large liblist library localparam macromodule medium module nand negedge nmos nor noshowcancelled
not notif0 notif1 or output parameter pmos posedge primitive pull0 pull1 pulldown pullup pulsestyle_ondetect
pulsestyle_onevent rcmos real realtime reg release repeat rnmos rpmos rtran rtranif0 rtranif1 scalared showcancelled
signed small specify specparam strong0 strong1 supply0 supply1 table task time tran tranif0 tranif1 tri tri0 tri1 triand
trior trireg unsigned use uwire vectored wait wand weak0 weak1 while wire wor xnor xor""".split())    # Verilog-2005


def vid(name):
    """a Verilog identifier for a BLIF or walker name: as it is when it is a simple one, escaped otherwise (a keyword
    such as wire included)"""
    ok = re.fullmatch(r'[A-Za-z_][A-Za-z0-9_$]*', name) and name not in KEYWORDS
    return name if ok else '\\' + name + ' '


def yosys_proof(a, name, b_in, v_by_key, compared):
    """Prove with Yosys that walker's module and the BLIF agree on the compared outputs, for every input word.

    A miter module instantiates both, joined input to input by the same matching as above, and raises `trigger` when any
    compared output differs; Yosys's SAT solver then proves trigger = 0 (sat -prove -verify). Module inputs the BLIF
    lacks are left free, so the proof covers every value of them too. Yosys reads the module's own text, not the module
    as this tool read it: walker.v in the proof folder is the .v file with everything but the module's header and the
    compared outputs' assign statements blanked (verbatim_cut), every other character, comments included, where it was.
    Returns 0 when proved."""
    exe = shutil.which('yosys') or shutil.which('yowasp-yosys')
    if not exe:
        print('compare_blif: --yosys needs yosys or yowasp-yosys on the PATH (pip install yowasp-yosys)')
        return 1
    taken = [n for n in read_modules(a.verilog) if n in ('aa_miter', 'aa_ref')]     # modules, not words in comments
    if taken:
        print(f'compare_blif: {a.verilog} has a module {taken[0]}, a name the proof uses for its own')
        return 1
    model = re.search(r'^\s*\.model\s+(\S+)', open(a.blif, encoding='utf-8').read(), re.M)
    model = model.group(1) if model else os.path.splitext(os.path.basename(a.blif))[0]
    out = os.path.splitext(a.verilog)[0] + '_yosys'
    os.makedirs(out, exist_ok=True)
    v_in = list(v_by_key.values())
    b_by_key = {key(x): x for x in b_in}
    ports = [f'p{k}' for k in range(len(v_in))]           # the miter's own input names: one per module input
    src = {}                                              # BLIF input -> the miter port that feeds it
    lines = ['// written by compare_blif.py --yosys: walker\'s module and the BLIF side by side, trigger when they differ',
             f'module aa_miter({", ".join(ports + ["trigger"])});'] + ([f'  input {", ".join(ports)};'] if ports else []) + \
            ['  output trigger;']
    conn_w = []
    for p, x in zip(ports, v_in):
        conn_w.append(f'.{vid(x)}({p})')
        b = b_by_key.get(key(x, 'i'))
        if b is not None:
            src[b] = p
    conn_b = [f'.{vid(x)}({src[x]})' for x in b_in]
    diffs = []
    for k, (o, vo) in enumerate(compared):
        lines.append(f'  wire w{k}, r{k};')
        conn_w.append(f'.{vid(vo)}(w{k})')
        conn_b.append(f'.{vid(o)}(r{k})')
        diffs.append(f'(w{k} ^ r{k})')
    lines += [f'  {vid(name)} walker_side ({", ".join(conn_w)});', f'  aa_ref blif_side ({", ".join(conn_b)});',
              f'  assign trigger = {" | ".join(diffs)};', 'endmodule', '']
    miter = os.path.join(out, 'miter.v')
    open(miter, 'w', newline='\n').write('\n'.join(lines))
    shutil.copyfile(a.blif, os.path.join(out, 'ref.blif'))      # Yosys runs in the folder, on relative names
    open(os.path.join(out, 'walker.v'), 'w', encoding='utf-8', newline='').write(   # the file's own characters
        verbatim_cut(a.verilog, name, {vo for _, vo in compared}))
    open(os.path.join(out, 'proof.ys'), 'w', newline='\n').write('\n'.join([
        'read_blif ref.blif', f'rename {model} aa_ref', 'read_verilog walker.v', 'read_verilog miter.v',
        'hierarchy -top aa_miter', 'flatten', 'opt -fast', 'sat -prove trigger 0 -verify', '']))
    t0 = time.time()
    tool = os.path.splitext(os.path.basename(exe))[0].lower()
    logf = os.path.join(out, 'proof.log')
    if os.path.exists(logf):
        os.remove(logf)                                  # a log left by an earlier run must not be read as this one's
    try:
        r = subprocess.run([exe, '-q', '-l', 'proof.log', '-s', 'proof.ys'], cwd=out, capture_output=True, text=True)
    except OSError as e:
        print(f'Yosys ({tool}) could not be started: {e}')
        return 1
    if not os.path.exists(logf):                         # it stopped before writing its log: show what it said
        print(f'Yosys ({tool}) NOT proved: it exited with status {r.returncode} and wrote no log '
              f'({os.path.relpath(out)}). Its output:')
        print((r.stderr + r.stdout).strip()[-1500:] or '(none)')
        return 1
    log = open(logf, encoding='utf-8', errors='replace').read()
    ok = r.returncode == 0 and 'SAT proof finished - no model found: SUCCESS!' in log
    print(f'Yosys ({os.path.splitext(os.path.basename(exe))[0].lower()}): {len(compared)} output{"s" if len(compared) != 1 else ""} '
          f'{"PROVED the same for every input word" if ok else "NOT proved"} ({time.time() - t0:.1f} s; '
          f'{os.path.relpath(out)}/proof.ys, proof.log)')
    if not ok:
        print((r.stderr or r.stdout).strip()[-600:])
    return 0 if ok else 1


# ------------------------------------------------------------------------------------------------------------------- main

def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    ap.add_argument('verilog', help="the .v file walker.py annotate wrote")
    ap.add_argument('blif', help='the BLIF the circuit was made from')
    ap.add_argument('--module', help='a regular expression for the module (default: the one with every BLIF output)')
    ap.add_argument('--max-nodes', type=int, default=5_000_000)
    ap.add_argument('--yosys', action='store_true',
                    help='also prove the compared outputs equal with Yosys (yosys or yowasp-yosys on the PATH)')
    a = ap.parse_args(argv)
    t0 = time.time()
    try:
        b_in, b_out, names = read_blif(a.blif)
        mods = read_modules(a.verilog)
        want = {key(o) for o in b_out}
        if a.module:
            cand = [n for n in mods if re.fullmatch(a.module, n)]
        else:
            cand = [n for n, (_, outs, _) in mods.items() if want <= {key(o, 'o') for o in outs}]
        if len(cand) != 1:
            raise Fail(f'{len(cand)} modules {"match " + a.module if a.module else "have every BLIF output"}'
                       f'{": " + ", ".join(cand[:6]) if cand else ""}')
        name = cand[0]
        v_in, v_out, eqs = mods[name]
        print(f'{a.blif}: {len(b_in)} inputs, {len(b_out)} outputs, {len(names)} .names')
        print(f'{a.verilog}: module {name}, {len(v_in)} inputs, {len(v_out)} outputs')
        b_in_by_key = index(b_in, where=f'{a.blif}: inputs ')
        index(b_out, where=f'{a.blif}: outputs ')
        v_by_key = index(v_in, 'i', where=f'{a.verilog}: inputs of {name}: ')
        o_by_key = index(v_out, 'o', where=f'{a.verilog}: outputs of {name}: ')
        missing = [x for x in b_in if key(x) not in v_by_key]
        if missing:
            raise Fail(f'BLIF inputs with no module input of the same name: {", ".join(missing[:8])}')
        extra = [x for x in v_in if key(x, 'i') not in b_in_by_key]
        m = bdd.Manager()
        var = {x: m.add(x) for x in dfs_inputs(b_in, b_out, names)}
        vvar = {v_by_key[key(x)]: f for x, f in var.items()}
        for x in extra:                                 # module inputs the BLIF lacks: variables of their own, named
            vvar[x] = m.add(f'module {name}: {x}')       # apart from the BLIF's (a module input ci is not BLIF's ci)
        ref = blif_functions(m, b_in, b_out, names, var, a.max_nodes)
        same, differ, skipped = [], [], []
        for o in b_out:
            vo = o_by_key.get(key(o))
            if vo is None or vo not in eqs:
                skipped.append((o, 'no assign in the module'))
                continue
            f = parse(m, eqs[vo], vvar)
            if f is None:
                skipped.append((o, f"walker wrote {vo} as 1'bx (too large to print)"))
            elif f == ref[o]:
                same.append((o, vo))
            else:
                w = m.one(m.xor(f, ref[o]))
                word = ' '.join([f'{x}={w.get(x, 0)}' for x in var if x in w] +
                                [f'{x} (module only)={w[f"module {name}: {x}"]}' for x in extra
                                 if f'module {name}: {x}' in w])
                differ.append((o, vo, f'where {word}' if word else 'on every input word'))   # no variable decides it
            if m.size() > a.max_nodes:
                raise Fail(f'more than {a.max_nodes} BDD nodes; try --max-nodes')
    except (Fail, OSError) as e:
        print(f'compare_blif: {e}')
        return 1
    others = len([x for x in v_out if key(x, 'o') not in want])
    print(f'{len(b_out)} BLIF output{"s" if len(b_out) != 1 else ""}: {len(same)} the same function, {len(differ)} different, {len(skipped)} not compared'
          f' ({m.size()} BDD nodes, {time.time() - t0:.1f} s)')
    for o, vo in same[:8]:
        print(f'  the same: {o} = {vo}')
    if len(same) > 8:
        print(f'  ... and {len(same) - 8} more the same')
    for o, vo, word in differ:
        print(f'  DIFFERENT: {o} and {vo}, {word}')
    for o, why in skipped:
        print(f'  not compared: {o}: {why}')
    if extra:
        print(f'  module inputs not in the BLIF (given variables of their own): {", ".join(extra[:6])}')
    if others:
        print(f'  not in the BLIF: {others} other outputs of {name} (inputs carried through, intermediate lines)')
    status = 0 if same and not differ and not skipped else 1
    cond = walker_conditions(a.verilog, name)
    if cond:                                            # the comparison is of the assignments; say when they are the
        print(f'  note: walker wrote {name} with conditions, so "the same" holds for the assignments as written,')
        print('  and they are the circuit only under these:')
        for x in cond:
            print('    ' + x)
    if a.yosys and (same or differ):                    # every compared output, so that Yosys judges each one itself
        status |= yosys_proof(a, name, b_in, v_by_key, same + [(o, vo) for o, vo, _ in differ])
    return status


if __name__ == '__main__':
    sys.exit(main())
