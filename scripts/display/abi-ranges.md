# Where cupid's display vtable actually points

Measured from `legacy-display-cupid-24A446.json` (379 slots, each an original target plus the
diversity its callers authenticate with):

| 1 MiB page | slots | what lives there |
|---|---|---|
| `0xfffffff00a100000` | 215 | `IOMobileFramebufferLegacy`'s own code, `0xfffffff00a189934..0xfffffff00a199d48` |
| `0xfffffff00b200000` | 132 | other kext text |
| `0xfffffff00b300000` | 23 | other kext text |
| `0xfffffff00b400000` | 9 | other kext text |

Eight targets are shared by two slots or more, which is expected: several entries dispatch to the
same base implementation.

## Why this matters

The handover note (and this repository's earlier README) quoted the display-kext text range as
`0xfffffff00a1778f0..0xfffffff00a19ab20`. That range covers **only the class's own methods -- 215 of
the 379 entries**. The remaining 164 dispatch into three other MiB pages at `0xb2`, `0xb3` and `0xb4`,
i.e. into other kexts entirely.

So the range is not "the display kext". Treating it that way would reserve the wrong span and leave
164 vtable entries pointing into text nobody accounted for. What we actually need to know, per slot,
is whether the target is ours to place (the class's own code) or must keep resolving into an existing
prelinked kext.

## What follows

1. The 215 in `0xa1` are the ones the owned subclass can displace: same code region, same kext.
2. The 164 elsewhere must stay bound to their original targets. They are *called*, not replaced.
3. Any prelink change must be stated per slot, not as a single range -- which is why the binding
   generator takes the whole 379-entry table rather than a span.

Corrected values to use instead of the single range:

- owned class code: `0xfffffff00a1778f0..0xfffffff00a19ab20` (unchanged, but only for these 215)
- inherited dispatch targets: the fixture itself, slots whose target falls outside that span
