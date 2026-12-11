"""compare_v.py -- compare one module's outputs across the .v files annotate wrote, output by output.

    python tools/compare_v.py "out/O64_K*_IP.v" --module "O64_K." --outputs "o0o|i[0-9]+o"

Each file's module whose name matches --module (a regular expression, matched whole) is read; for each output that
every file's module assigns (and whose name matches --outputs, if given), the right-hand sides are compared as text.
The reader accepts only right-hand sides that read the module's own inputs, with ! ~ & ^ | parentheses and constants, so
the same text is the same function of the inputs of those names; unequal text can still be an equal function written in
another form (walker's text depends on the variable order). Outputs that only some files have, or that --outputs leaves out (a circuit's own
intermediate lines, which may share names with another's), are counted, not compared. An output that walker wrote as
1'bx (too large to print) cannot be compared and counts against the check. Modules are read as compare_blif.py reads
them: a body of anything but assign statements, an output assigned twice, or a right-hand side that reads a name other
than an input of the module, is refused. The comparison is of the assignments as written; when walker wrote a module
with conditions (the '// walker:' comment above it, such as one word walked), the report repeats them in a note. Patterns are expanded here, so
quoting them works in any shell.

A file named twice (out/a.v and out/./a.v, or a hard link to it) counts once. The exit status is 0 only when at least two files were read, at
least one output was compared, and every compared output is written the same in all files; --files N and --compared N
also require exactly that many files and outputs compared (the o64 check: --files 5 --compared 131).

Copyright 2026 Zettaflops LLC. Licensed under the Apache License, Version 2.0 (see LICENSE and NOTICE).
"""
import argparse
import glob
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from compare_blif import Fail, read_modules, walker_conditions                         # noqa: E402


def modules(path):
    """{module name: {output: expression}}, read as compare_blif.py reads them (a body of anything but assign
    statements, or an output assigned twice, is refused)"""
    return {n: eqs for n, (_, _, eqs) in read_modules(path).items()}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    ap.add_argument('files', nargs='+', help='.v files or patterns')
    ap.add_argument('--module', required=True, help='a regular expression for the module name')
    ap.add_argument('--outputs', help='a regular expression for the outputs to compare (default: every output in all)')
    ap.add_argument('--files', type=int, metavar='N', dest='nfiles', help='require exactly N files')
    ap.add_argument('--compared', type=int, metavar='N', help='require exactly N outputs compared')
    a = ap.parse_args(argv)
    files, seen = [], set()                     # one file named two ways (a/b.v, a/./b.v, a hard link) counts once
    for f in sorted({f for p in a.files for f in (glob.glob(p) or [p])}):
        try:
            st = os.stat(f)
            r = (st.st_dev, st.st_ino) if st.st_ino else os.path.normcase(os.path.realpath(f))
        except OSError:
            r = os.path.normcase(os.path.realpath(f))
        if r not in seen:
            seen.add(r)
            files.append(f)
    if len(files) < 2 or (a.nfiles is not None and len(files) != a.nfiles):
        sys.exit(f'compare_v: {len(files)} files ({", ".join(files[:6])}); '
                 f'{"need at least two" if a.nfiles is None else f"expected {a.nfiles}"}')
    mods = []
    for f in files:
        try:
            found = [(n, outs) for n, outs in modules(f).items() if re.fullmatch(a.module, n)]
        except (Fail, OSError) as e:
            sys.exit(f'compare_v: {e}')
        if len(found) != 1:
            sys.exit(f'{f}: {len(found)} modules match {a.module}')
        mods.append((f, *found[0]))
        print(f'{f}: module {found[0][0]}, {len(found[0][1])} outputs')
    every = set.intersection(*(set(o) for _, _, o in mods))
    chosen = {o for o in every if not a.outputs or re.fullmatch(a.outputs, o)}
    unknown = sorted(o for o in chosen if any("1'bx" in outs[o] for _, _, outs in mods))
    common = chosen - set(unknown)
    same = sorted(o for o in common if len({outs[o] for _, _, outs in mods}) == 1)
    differ = sorted(o for o in common if o not in same)
    carried = [o for o in same if re.fullmatch(r'\w+', mods[0][2][o]) and mods[0][2][o][:-1] == o[:-1]]
    print(f'{len(every)} outputs in all {len(mods)} modules; {len(common)} compared: {len(same)} the same, '
          f'{len(differ)} written differently')
    for o in same:
        if o not in carried:
            e = mods[0][2][o]
            print(f'  the same: {o} = {e[:150]}{" ..." if len(e) > 150 else ""} ({len(e)} characters)')
    if carried:
        print(f'  the same: {len(carried)} inputs carried along ({carried[0]} = {mods[0][2][carried[0]]}, ...)')
    for o in differ:
        print(f'  written differently: {o}')
    for o in unknown:
        print(f"  cannot compare: {o} (written as 1'bx in at least one file)")
    for f, n, outs in mods:
        own = sorted(set(outs) - common)
        if own:
            print(f'  not compared: {len(own)} other outputs of {n} ({", ".join(own[:4])}{", ..." if len(own) > 4 else ""})')
    fail = []
    if not common:
        fail.append('no output compared')
    if a.compared is not None and len(common) != a.compared:
        fail.append(f'{len(common)} outputs compared, expected {a.compared}')
    if unknown:
        fail.append(f'{len(unknown)} cannot be compared')
    conds = {}                                  # the '// walker:' conditions above each module, as compare_blif.py
    for f, n, _ in mods:                        # reports them: the assignments are the circuit only under these
        c = tuple(walker_conditions(f, n)[1:])          # the lines after 'walker: NAME is this function only ...'
        if c:
            conds.setdefault(c, []).append(f)
    for c, fs in conds.items():
        which = 'all' if len(fs) == len(mods) else f'{len(fs)} of the {len(mods)}'
        print(f'  note: walker wrote the module in {which} files with conditions, so "the same" holds for the assignments '
              'as written,')
        print('  and they are the circuit only under these:')
        for x in c:
            print('    ' + x)
    for f in fail:
        print(f'compare_v: {f}')
    return 1 if differ or fail else 0


if __name__ == '__main__':
    sys.exit(main())
