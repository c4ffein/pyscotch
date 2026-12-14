# Proposed patches

Patches written for upstream that PyScotch does not apply itself. Each file
pairs with an entry in `../QUESTIONS_FOR_SCOTCH_TEAM.md` giving the mechanism
and a C-only repro.

Patches PyScotch *does* apply are catalogued in `pyscotch/_scotch_patches/`
and are not duplicated here; those that are also proposals upstream:

- `scotch-7.0.16-bgraph-bipart-gg-determinism.patch` — restores
  reproducibility and best-pass selection in the multi-threaded
  `bgraphBipartGg()` (7.0.16 regression, upstream `7a934a8`). Shipped as a
  confirmed-only behavioral patch; proposed upstream 2026-10-08.

Documentation patches (no finding in `QUESTIONS_FOR_SCOTCH_TEAM.md`):

- `scotch-7.0.18-docs/` — five patches against v7.0.18: man page masters
  aligned with the options actually implemented, typo/English pass and
  copy-paste fixes in the guides. See its README for what was not verified
  and for the code-level oddities found on the way. Not yet sent upstream.
