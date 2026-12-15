#!/usr/bin/env python3
"""Classify every slot of the cupid display vtable by where its target lives.

Two classes matter, and they behave differently:

  owned      the target sits inside IOMobileFramebufferLegacy's own code span, so the owned subclass
             can displace it: we place the replacement, same kext, same region
  inherited  the target sits in another kext entirely; those entries are *called*, never replaced,
             and any prelink change has to keep them resolving to their original address

The span is a property of the device's fileset, not a universal constant, so it is a parameter.
Writes a CSV next to the generated bindings; the counts go to stdout.
"""
import argparse
import collections
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

# IOMobileFramebufferLegacy's own text in the cupid 24A446 fileset.
DEFAULT_OWNED = (0xfffffff00a1778f0, 0xfffffff00a19ab20)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--fixture', default=ROOT / 'scripts/display/legacy-display-cupid-24A446.json')
    parser.add_argument('--out', default=ROOT / 'build/cupid-legacy-display/slot-origins.csv')
    parser.add_argument('--owned', default='%x..%x' % DEFAULT_OWNED)
    args = parser.parse_args()

    low, high = (int(part, 16) for part in args.owned.split('..'))
    fixture = json.loads(Path(args.fixture).read_text())
    targets = [int(target, 16) for target, _ in fixture['slots']]
    diversities = [int(diversity, 16) for _, diversity in fixture['slots']]
    names = {slot: name for name, slot in fixture['methods'].items()}
    renames = {}
    for base, value in fixture['names'].items():
        slot = fixture['methods'].get(base)
        if slot is None:
            slot = int(base[len('opaque'):])
        renames.setdefault(slot, value[0])

    shared = collections.Counter(targets)
    rows = ['slot,target,diversity,name,origin,page,shared_with']
    counts = collections.Counter()
    for slot, (target, diversity) in enumerate(zip(targets, diversities)):
        origin = 'owned' if low <= target <= high else 'inherited'
        counts[origin] += 1
        name = names.get(slot) or renames.get(slot) or ''
        shared_with = shared[target] - 1
        rows.append(f'{slot},0x{target:x},0x{diversity:x},{name},{origin},0x{target >> 20 << 20:x},{shared_with}')

    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text('\n'.join(rows) + '\n')

    pages = collections.Counter(f'0x{(t >> 20) << 20:x}' for t, _ in zip(targets, diversities))
    print(f'owned {counts["owned"]} inherited {counts["inherited"]} total {len(targets)}')
    print('pages:', ' '.join(f'{page}={count}' for page, count in sorted(pages.items())))
    print(f'wrote {out}')


if __name__ == '__main__':
    main()
