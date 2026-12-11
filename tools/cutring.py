"""cutring.py -- the forward cascade of an aasrc/4LAL benchmark ring (benchmarks/W4_*) as one .SUBCKT, for walker.py
annotate. It made cir/TI74181_IP.cir and cir/O64_K2_IP.cir ... O64_K6_IP.cir from a clone of aasrc/4LAL beside this one:

The ring's instances from node 0 to node N (buffers k -> k+1 for k < N, and the forward gates, which read hold copies at
node N+1 when they sit at the last node), N read from the deck's header ("N = 4 phases forward"), become one subcircuit.
Its ports are the nets it shares with the rest of the ring plus every node-N line, renamed into 4L.cir's roles: node 0 -> xi
(input, tick 0), node N -> xo (output, tick N), node N+1 -> xq (hold copy, tick N+1), stems shortened (IA0 -> a0,
GF0 -> f0, II102 -> i102, GO0 -> o0). A `* walker:` line moves the roles' ticks (roles=i:0,o:N,q:N+1) and asks for the
inputs in depth-first order (order=dfs). The deck includes 4L.cir and 2L.cir, which it expects beside it.

    python tools/cutring.py ../4LAL/benchmarks/W4_TI74181_K5/W4_TI74181_K5.cir cir/TI74181_IP.cir TI74181
    python tools/cutring.py ../4LAL/benchmarks/W4_O64_K2/W4_O64_K2.cir cir/O64_K2_IP.cir O64_K2      (and K3 ... K6)
"""
import os
import re
import sys

if len(sys.argv) != 4 or sys.argv[1] in ('-h', '--help'):
    print(__doc__.strip() + '\n\nusage: python tools/cutring.py RING.cir OUT.cir NAME')
    sys.exit(0 if sys.argv[1:2] in (['-h'], ['--help']) else 2)
ring, out, NAME = sys.argv[1], sys.argv[2], sys.argv[3]
text = open(ring).read()
lines = text.split('\n')
N = int(re.search(r'N = (\d+) phases forward', text).group(1))
word = lambda l, k: l.split()[k].lower() if len(l.split()) > k else ''
a = next(i for i, l in enumerate(lines) if word(l, 0) == '.subckt' and word(l, 1).startswith('wring'))
b = next(i for i, l in enumerate(lines) if i > a and word(l, 0) == '.ends')
net = re.compile(r'^(n?)(\w+?)_(\d+)([TC])$', re.I)
CLK = {'L0', 'L1', 'L2', 'L3', 'nsub', 'psub'}


def nodes(toks):
    return sorted({int(m.group(3)) for t in toks for m in [net.match(t)] if m})


inside, outside = [], []
canon = {}                                      # SPICE names ignore case: one spelling per name, the first one met
defined = {word(l, 1) for l in lines if word(l, 0) == '.subckt'}
for l in lines[a + 1:b]:
    if not l.strip() or l.lstrip()[0] in '*$' or word(l, 0) == '.ic' or l.lstrip()[0] in 'cC':
        continue                                # comments; .ic (the cut's starting values come from its roles);
                                                # capacitors (walker does not read them)
    if l.lstrip()[0] in 'xX':
        code = re.split(r'\s[$;]', l, maxsplit=1)[0]  # an inline comment ($ or ; after a space) is no part of the line
        toks = [canon.setdefault(t.lower(), t) for t in code.split()]
        if not (toks[-1].upper().startswith('W_') and toks[-1].lower() in defined or toks[-1].upper().startswith('L4_')):
            sys.exit(f'{ring}: "{l.strip()[:60]}": an instance of {toks[-1]}, which is neither a gate the ring defines '
                     '(W_...) nor a 4L.cir cell (L4_...): cutring reads the rings aasrc/4LAL writes')
    else:                                       # a line this tool does not read would be dropped from the cut
        sys.exit(f'{ring}: "{l.strip()[:60]}" in WRING is not an instance (X), .ic or capacitor line: '
                 'cutring reads the rings aasrc/4LAL writes')
    ns = nodes(toks)
    fwd_gate = any('f_m' in t.lower() for t in toks)
    fwd_buf = toks[-1].upper().startswith('L4_') and len(ns) == 2 and ns[1] == ns[0] + 1 and ns[0] < N
    (inside if fwd_gate or fwd_buf else outside).append(toks)
pins = lambda toks: [t for t in toks[1:-1] if '=' not in t]
used_in = {t for toks in inside for t in pins(toks)}
used_out = {t for toks in outside for t in pins(toks)}
nodeN = {t for t in used_in if net.match(t) and int(net.match(t).group(3)) == N}   # every line the cascade delivers
shared = sorted(t for t in (used_in & used_out) | nodeN if t.lower() not in {c.lower() for c in CLK})   # (a gate may return its own output to rest: no one else uses it)


def short(stem):
    s = stem.lower()
    return s[1:] if s[0] in 'ig' else s


role = {0: 'i', N: 'o', N + 1: 'q'}
rename = {}
for t in shared:
    m = net.match(t)
    if not m:
        sys.exit(f'{t}: not a line net')
    neg, stem, k, rail = m.group(1), m.group(2), int(m.group(3)), m.group(4)
    if k not in role:
        sys.exit(f'{t}: a shared net at node {k}')
    rename[t] = f'{neg.lower()}{short(stem)}{role[k]}{rail.upper()}'
key = lambda t: (net.match(t).group(3).zfill(2), net.match(t).group(2), net.match(t).group(1), net.match(t).group(4).upper() == 'C')
ports = [rename[t] for t in sorted(rename, key=key)]
defs = []
for name in sorted({toks[-1] for toks in inside if toks[-1].upper().startswith('W_')}):
    i = next(j for j, l in enumerate(lines) if word(l, 0) == '.subckt' and word(l, 1) == name.lower())
    k = next(j for j, l in enumerate(lines) if j > i and word(l, 0) == '.ends')
    defs += lines[i:k + 1] + ['']
body = [' '.join(rename.get(t, t) for t in toks) for toks in inside]
src = os.path.splitext(os.path.basename(ring))[0]
ngates = sum(1 for t in inside if t[-1].upper().startswith('W_'))
hdr = [
    f'* {os.path.basename(out)} -- {NAME} as one 4LAL IP block: the forward cascade (nodes 0 to {N}) of aasrc/4LAL\'s',
    f'* benchmarks/{src} ring ({ngates} gates, {len(inside) - ngates} buffers), cut out by tools/cutring.py. Inputs at tick 0 (ports',
    f'* ending in i), outputs at tick {N} (ending in o): the outputs, the inputs carried along, and the intermediate lines the',
    f'* reverse cascade reads; hold copies at tick {N + 1} (ending in q), which the last gates read. Its buffers are 4L.cir\'s,',
    '* PASS and PHAS2 are 2L.cir\'s.',
    f'* walker: {NAME} roles=i:0,o:{N},q:{N + 1} order=dfs',
    "* The gates' m ports are their own internal nodes, one set per instance:",
    '* walker: internal=m[fn][0-9]+',
    '',
    '.param flag4lc=0                  $ read by 2L.cir; a bench sets it in aa.cir',
    '.include 4L.cir',
    '.include 2L.cir',
    '',
]
sub = [f'.SUBCKT {NAME} {" ".join(ports)} L0 L1 L2 L3 nsub psub'] + body + [f'.ENDS {NAME}', '']
with open(out, 'w', newline='\r\n') as f:
    f.write('\n'.join(hdr + defs + sub))
print(f'{out}: N={N}, {len(inside)} instances ({ngates} gates), {len(ports)} port nets, {len(defs)} definition lines')
