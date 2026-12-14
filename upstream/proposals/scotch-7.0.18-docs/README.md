# Documentation and man page patches against Scotch v7.0.18

Five patches (`git am`-ready, base: tag `v7.0.18`, 275a9212). They only touch
`man/man1/*.1.txt`, `man/man1/Makefile` and `doc/src/**/*.tex`. The generated
`man/man1/*.1` files and the PDFs are **not** part of the patches.

| Patch | Scope | Review effort |
|---|---|---|
| 0001 | Man page masters vs. options actually parsed in `src/scotch/*.c` (+ typos in the pages, `txt2man -I` flags) | each item is listed in the commit message with its origin |
| 0002 | Removes the "version 5.1" note of `dgmap.1.txt` | **to confirm**: drop the patch if the limitation still holds |
| 0003 | Typos and English grammar in the four guides; no content change, no re-wrapping | low |
| 0004 | Copy-paste and consistency errors in the guides (routine names, prototypes, parameter names, wrong statements, LaTeX slips) | each one checked against the prototype and/or the sources; worth a read |
| 0005 | "Programs" sections of both user's guides vs. implemented options | new text for `-f`, `-ro`, `-rr`, `-rv`, `-d`, `-o`, `-b`, `-q`: wording to check |

## How it was checked

- Every man page change was checked against the option parsing code of the
  program (`switch (argv[i][1])`), not only against its usage string.
- Man pages were regenerated with `txt2man` (gawk 5.4) and rendered with
  groff. On pristine v7.0.18 this setup reproduces the committed `*.1` files
  byte for byte (date line aside) for 23 pages out of 24 (`gout.1` differs in
  its last example, patch or no patch), so the rendering of the patched
  pages is representative. Before/after text renderings are in the archive.
- The four guides were built (`latex`, `bibtex`, `dvips`, `ps2pdf`; TeX Live
  2026) before and after the patches: no error, same page counts but for
  the PT-Scotch guide (117 to 118 pages, new option entries), same warnings
  minus one (`sec-lib-func-graphpartovl` is no longer multiply defined). One
  already overfull prototype line in `s_l.tex` (`scotchfarchcmpltw`) is 6pt
  wider.
- Not done: no program was run; the "source read only" items below have no
  reproducer.

## Found on the way, deliberately not patched

Source read only (v7.0.18), no reproducer run.

Usage strings which disagree with the code:
- `mord.c:87` lists `-t<file>`; there is no `case 't'` at option level
  (0001 and 0005 remove it from the man page and the guide; the alternative
  is to implement it as in `gord`).
- `gdump.c:68` lists `-b<base>`; the option is not parsed.
- `gmap.c:105` says "default: 0.05" for `-b`; `gmap.c:170` sets `kbalval = 0.01`
  (`dgmap.c:150` does use 0.05).
- `gscat.c:71` does not show the file names as optional.
- `amk_grf.c:86`: `-b` is said to be "for 'deco 0' architectures" while line 85
  speaks of 'deco 1'; `s_p.tex` (`amk_grf`, option `-2`) says "rather than deco 0".

Option parsing:
- `gmap.c:279`, `dgmap.c:272`: `if (argv[i][1] == '\0')` tests the option
  letter itself and can never be true; `argv[i][2]` was meant. A bare `-q`
  for gmap/dgmap reports "invalid cluster load ''" instead of "missing parameter".
- `gcv.c:187`, `mcv.c:160`: after the search loop on `C_outFormatTab`, the
  end-of-table test reads `C_inpFormatTab[j]`. In `mcv` the output table is
  shorter than the input one, so an unknown `-o` letter may go undiagnosed.
- `dgtst.c:146`: the file name test lacks the `argv[i][1] == '.'` case that
  all other programs have, so `-.gz` (compressed standard stream) is taken as
  an option; names starting with `+` are taken as options too.
- `dggath.c`, `dgscat.c`, `dgtst.c`: lowercase `-v` also prints the version.

Documentation points left to the authors:
- `p_l.tex`, `SCOTCH_dmeshBuildAdm`: the C and Fortran prototypes are a copy
  of the ones of `SCOTCH_dgraphBuild`; the prose below describes the real
  parameters (`library_dmesh_build_adm.c:75`).
- `p_l.tex`, `SCOTCH_dgraphBand`: C prototype says `fronlocnbr`/`fronloctab`,
  Fortran prototype and text say `seedlocnbr`/`seedloctab`.
- `p_l.tex`, `SCOTCH_dgraphSizeof`: refers to `scotch.h` (probably `ptscotch.h`).
- `p.tex` abstract: "\ptscotch\ and \libscotch" (probably `\libptscotch`).
- `s_l.tex`, `*GeomLoad*`/`*GeomSave*` Fortran prototypes: no trailing `ierr`.
- `s_l.tex`, block splitting method: `cmin={\it wght}` but the text speaks of {\it size}.
- `s_l.tex`: `\label{sec-lib-graph-tab-load}` is defined twice.
- `s_p.tex:77`: dynamic threading "starting from version 6.1.0", listed in
  `s_c.tex` among the changes of 7.0.
- `s_p.tex`, `gout`: "-om and -gn always imply -mn" is not what `gout_c.c` does.
- `s_p.tex`, `gcv`: the `-im<base>` sub-parameter and the square/assembled
  constraints are documented in the man page (0001) but not in the guide.
- `mtst.1.txt` and `s_p.tex`: "edge weights" are announced, `mtst.c` prints none.
- `m_d.tex`: `domnnbr` item listed twice; `m_n.tex`: `src` prefix listed twice;
  `m_c.tex`: one sentence duplicated around l.943/953, one verbless around l.198.
- Whether option `-t` of `gord`/`dgord` writes the parent column block number
  (guides) or the index of its first vertex (man pages) was not checked.
