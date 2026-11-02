"""
`pyscotch scotch` — download, compile, and manage Scotch libraries locally.

A wheel/sdist install has no Scotch source tree, so this builds one from a
pinned upstream release: preflight the toolchain, fetch + checksum the source,
compile the sequential (and optionally parallel) libraries with the
_32/_64-suffixed symbols PyScotch expects, and stage them into the on-disk
store (see _store.py). Builds live side by side; `use` marks a default that
discovery then prefers over the bundled wheel libraries.

Design notes:
  - Preflight FIRST, and hard-stop with a consolidated, distro-aware fix list
    before touching the network or a compiler — no half-built state.
  - Every external step (download, extract, make) captures output and, on
    failure, prints a focused diagnosis (recognising the common Scotch build
    traps) instead of a raw traceback.
  - Checksums are pinned but overridable (--sha256) because GitLab archive
    tarballs are not guaranteed byte-stable forever.
"""

import hashlib
import os
import platform
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import urllib.request
from pathlib import Path

from . import _store

# ---------------------------------------------------------------------------
# Known upstream releases (GitLab archive tarballs). Checksums recorded
# 2026-07-15 (7.0.13: 2026-08-08; 7.0.14-7.0.16: 2026-10-08; 7.0.17: 2026-10-12; 7.0.18: 2026-11-02); override with
# --sha256 for other versions/patches or if GitLab regenerates an archive.
# --url overrides the source entirely.
# ---------------------------------------------------------------------------
_GITLAB = "https://gitlab.inria.fr/scotch/scotch/-/archive/v{v}/scotch-v{v}.tar.gz"
_KNOWN_VERSIONS = {
    "7.0.18": "2cbdcf6da5a08ca31437d7c967b243b3c96d621409ecb710768de2aa2e09802d",
    "7.0.17": "d8bc97540e83520f5218ebc6ed44ee370e0faa1e9c68d5e3c4cd8db0c683d48b",
    "7.0.16": "76557a986c2bbcc08a122e21113f77266e08b584bc2d2d3a0dede39572d1af78",
    "7.0.15": "5f8b558caa30eb5455fd896b763ad911822281c402e76b4afcd17c64eebc2898",
    "7.0.14": "35e9d27edba28497876be3c338ff2ac5fa2835a3f15ce8196085f3cb669491b1",
    "7.0.13": "6457d1f177fce9c07324b8c57ad1086402b0e61bd9ecf5c30b2b481944ea8fe7",
    "7.0.12": "870bf681e7e40b6b01c3890dbe7b27da2617660f1722541919a865a6729dcbf2",
    "7.0.11": "ce1ea6e16ca36ae91426a360f639c8f575fccebc0116fbcb381f164c5e862768",
}


_VERSION_RE = re.compile(r"^(\d+)\.(\d+)\.(\d+)(?:[-._]?(alpha|a|beta|b|rc)[-._]?(\d*))?$")
_PRERELEASE_RANK = {"alpha": 0, "a": 0, "beta": 1, "b": 1, "rc": 2}


def _version_key(version: str):
    """Sort key: a pre-release (7.0.18rc1) sorts before its release (7.0.18),
    and rc2 after rc1."""
    m = _VERSION_RE.match(version)
    if m is None:
        raise ValueError(f"unrecognised Scotch version {version!r} (expected X.Y.Z or X.Y.Z[-]rcN)")
    major, minor, patch, stage, num = m.groups()
    rank = _PRERELEASE_RANK[stage] if stage else 3  # a release outranks every pre-release
    return (int(major), int(minor), int(patch), rank, int(num or 0))


# Catalogued releases we deliberately neither ship nor recommend: upstream
# releases known to be defective for PyScotch's contract (reason + pointer).
# They stay buildable EXPLICITLY (`pyscotch scotch build 7.0.16`, with their
# behavioral patches offered), but latest_version() skips them, the shipped
# build stays on the newest non-skipped release, and the release-watch CI job
# stays green while a skipped release is upstream's newest tag. Retire an
# entry when the next upstream release passes `make test-reproducibility`.
_SKIPPED_VERSIONS = {
    "7.0.18": (
        "multi-threaded bgraphBipartGg() is still nondeterministic under "
        "SCOTCH_DETERMINISTIC=1 (bgraph_bipart_gg.c is unchanged since "
        "7.0.17: same seeding race, same missing deterministic guard); fails "
        "`make test-reproducibility` on the pristine build "
        "(QUESTIONS_FOR_SCOTCH_TEAM.md 2026-10-08, 7.0.18 status)"
    ),
    "7.0.17": (
        "multi-threaded bgraphBipartGg() is still nondeterministic under "
        "SCOTCH_DETERMINISTIC=1 (the 7.0.16 seeding race and the missing "
        "deterministic guard are untouched; only the best-pass selection was "
        "fixed upstream); fails `make test-reproducibility` on the pristine "
        "build (QUESTIONS_FOR_SCOTCH_TEAM.md 2026-10-08, 7.0.17 status)"
    ),
    "7.0.16": (
        "multi-threaded bgraphBipartGg() is nondeterministic even under "
        "SCOTCH_DETERMINISTIC=1 (upstream commit 7a934a8; fails `make "
        "test-reproducibility`; QUESTIONS_FOR_SCOTCH_TEAM.md 2026-10-08)"
    ),
}

# The release this repo builds and ships: git submodule, wheels, docs API
# data. Test-guarded to equal the submodule's version and to be the newest
# non-skipped catalogued release (the reproducibility harness is the gate a
# release must pass before this moves).
_SHIPPED_VERSION = "7.0.15"


def latest_version() -> str:
    """The newest NON-SKIPPED version in the curated catalog (sha-pinned,
    validated; quickfix patches applied automatically where needed). Single
    source of truth for every 'which version should I build?' default and
    hint."""
    return max((v for v in _KNOWN_VERSIONS if v not in _SKIPPED_VERSIONS), key=_version_key)


def latest_pristine_version() -> str:
    """The newest non-skipped catalog version that builds without any
    quickfix patch — what to suggest as a fallback when a patched build went
    wrong."""
    return max(
        (v for v in _KNOWN_VERSIONS if not _PATCHES.get(v) and v not in _SKIPPED_VERSIONS),
        key=_version_key,
    )


def shipped_version() -> str:
    """The release the repo's own builds and wheels ship (see _SHIPPED_VERSION)."""
    return _SHIPPED_VERSION


def skipped_versions() -> dict:
    """{version: reason} for catalogued releases deliberately not shipped."""
    return dict(_SKIPPED_VERSIONS)


# Bundled "quickfix" patches, applied live to the extracted source before
# building (unless --pristine). Keyed by exact version; each entry is
# (patch filename in pyscotch/_scotch_patches/, one-line reason). These fix real
# upstream build breaks under PyScotch's suffixed (-DSCOTCH_RENAME_ALL) build,
# so they are ON BY DEFAULT — a pristine 7.0.12 simply does not compile.
_PATCHES = {
    "7.0.12": [
        (
            "scotch-7.0.12-rename-all-fix.patch",
            "register SCOTCH_meshBuildElem & SCOTCH_memFree in the RENAME_ALL "
            "table (upstream omission; breaks suffixed builds; fixed upstream in 7.0.13)",
        ),
    ],
}


def _patches_dir():
    return Path(__file__).parent / "_scotch_patches"


def patches_for(version):
    """[(filename, reason)] bundled for a version (empty if none)."""
    return _PATCHES.get(version, [])


# How CI proves a quickfix did its job: the suffixed symbol the patched
# libscotch.so must export, and the diagnosis string a --pristine build of
# that version must fail with. Consumed by scripts/ci_matrix.py.
# `pristine_build` names the variant whose --pristine build must FAIL with
# `pristine_grep` in its output (a quickfix's gap may live in libptscotch only).
_PATCH_VERIFY = {
    "7.0.12": {
        "symbol": "SCOTCH_meshBuildElem_64",
        "pristine_grep": "SCOTCH_meshBuildElem",
        "pristine_build": "--sequential",
    },
}


# Bundled BEHAVIORAL patches: unlike quickfixes they change the library's
# RESULTS, not just whether it compiles — so they are never applied silently.
# Each entry is (patch filename in pyscotch/_scotch_patches/, description shown to
# the user, needs_confirmation). At build time a confirming prompt is shown
# (TTY), or the patch is skipped with a note (non-interactive) unless
# --auto-allow-behavioral-patches is passed. Policy: a behavioral patch is
# temporary — it must have a QUESTIONS_FOR_SCOTCH_TEAM.md entry and is
# retired the day upstream ships the fix. Wheels and the repo's own default
# builds stay pristine upstream behavior.
_BEHAVIORAL_PATCHES = {
    "7.0.18": [
        (
            "scotch-7.0.18-bgraph-bipart-gg-determinism.patch",
            "restore reproducibility in the multi-threaded bgraphBipartGg() "
            "(7.0.16 regression, upstream commit 7a934a8, still present in "
            "7.0.18: worker PRNGs seeded from the shared generator mid-draw; "
            "SCOTCH_DETERMINISTIC ignored). Same patch as for 7.0.17: "
            "bgraph_bipart_gg.c is unchanged. See QUESTIONS_FOR_SCOTCH_TEAM.md "
            "2026-10-08.",
            True,
        ),
    ],
    "7.0.17": [
        (
            "scotch-7.0.17-bgraph-bipart-gg-determinism.patch",
            "restore reproducibility in the multi-threaded bgraphBipartGg() "
            "(7.0.16 regression, upstream commit 7a934a8, still present in "
            "7.0.17: worker PRNGs seeded from the shared generator mid-draw; "
            "SCOTCH_DETERMINISTIC ignored). 7.0.17 already fixes the "
            "best-pass selection half. See QUESTIONS_FOR_SCOTCH_TEAM.md "
            "2026-10-08.",
            True,
        ),
    ],
    "7.0.16": [
        (
            "scotch-7.0.16-bgraph-bipart-gg-determinism.patch",
            "restore reproducibility and best-pass selection in the "
            "multi-threaded bgraphBipartGg() (7.0.16 regression, upstream "
            "commit 7a934a8: worker PRNGs seeded from the shared generator "
            "mid-draw; SCOTCH_DETERMINISTIC ignored; last improving pass "
            "kept instead of the best). See QUESTIONS_FOR_SCOTCH_TEAM.md "
            "2026-10-08.",
            True,
        ),
    ],
}


def behavioral_patches_for(version):
    """[(filename, description, needs_confirmation)] for a version."""
    return _BEHAVIORAL_PATCHES.get(version, [])


def _approved_behavioral(version, pristine=False, auto_allow=False, _input=input, _isatty=None):
    """Which behavioral patches the user approves for this build.

    Resolution per patch: --pristine skips everything; --auto-allow (or a
    catalog entry with needs_confirmation=False) approves without asking; a
    TTY gets a [Y/n] prompt; a non-interactive build skips with a note naming
    the flag. Kept pure (injectable input/isatty) so tests can drive it.
    """
    if pristine:
        return []
    isatty = sys.stdin.isatty() if _isatty is None else _isatty
    approved = []
    for fname, description, confirm in behavioral_patches_for(version):
        if auto_allow or not confirm:
            approved.append(fname)
            continue
        if not isatty:
            print(
                f"  ! Skipping recommended behavioral patch (not a TTY): {fname}\n"
                "    Pass --auto-allow-behavioral-patches to apply it in "
                "non-interactive builds."
            )
            continue
        print(f"We strongly recommend this patch: {description}")
        ans = _input(f"Apply {fname}? [Y/n] ").strip().lower()
        if ans in ("", "y", "yes"):
            approved.append(fname)
        else:
            print(f"  Not applying {fname} (your call — stock upstream behavior kept).")
    return approved


# Base CFLAGS mirror pyscotch/_scotch_patches/Makefile.inc.default (the flags PyScotch's own
# builds use). Per-build we append -DINTSIZE64 / -DSCOTCH_NAME_SUFFIX / RENAME.
#
# -Werror=implicit-function-declaration is deliberate and load-bearing: under
# -DSCOTCH_RENAME_ALL a Fortran stub calls the *unsuffixed* API name, and when a
# release's symbol-rename table omits an entry (the 7.0.12 SCOTCH_meshBuildElem
# regression) that call has no visible prototype. GCC >= 14 rejects an implicit
# declaration by default, but older GCC only *warns* and silently produces a
# library whose public suffixed export is missing. Forcing it to an error makes
# such a broken release fail at compile-time *on every compiler*, deterministically,
# with the offending SCOTCH_ symbol named in the output (see _diagnose_make_output).
_BASE_CFLAGS = (
    "-O3 -fPIC -U_FORTIFY_SOURCE -DCOMMON_FILE_COMPRESS_GZ -DCOMMON_PTHREAD "
    "-DCOMMON_PTHREAD_AFFINITY_LINUX -DCOMMON_RANDOM_FIXED_SEED "
    "-DSCOTCH_MPI_ASYNC_COLL -DSCOTCH_PTHREAD -DSCOTCH_PTHREAD_MPI -DSCOTCH_RENAME "
    "-Werror=implicit-function-declaration"
)


def _makefile_inc(cc: str, mpicc: str) -> str:
    """Render a Scotch Makefile.inc using the detected compilers."""
    return "\n".join(
        [
            "EXE        =",
            "LIB        = .so",
            "OBJ        = .o",
            "MAKE        = make",
            f"AR        = {cc}",
            "ARFLAGS        = -shared -o",
            "CAT        = cat",
            f"CCS        = {cc}",
            f"CCP        = {mpicc}",
            f"CCD        = {mpicc}",
            "FCS        = gfortran",
            f"CFLAGS        = {_BASE_CFLAGS}",
            "CLIBFLAGS    = -shared -fPIC",
            "LDFLAGS        = -lz -lm -lrt -pthread -Xlinker --no-as-needed",
            "CP        = cp",
            "FLEX        = flex",
            "LN        = ln",
            "MKDIR        = mkdir -p",
            "MV        = mv",
            "RANLIB        = echo",
            "BISON        = bison",
            "",
        ]
    )


# ---------------------------------------------------------------------------
# Preflight
# ---------------------------------------------------------------------------
class Check:
    """One preflight result."""

    def __init__(self, name, ok, detail="", fix=""):
        self.name = name
        self.ok = ok
        self.detail = detail
        self.fix = fix


def _flex_version_ok():
    """(ok, version_str). Scotch needs flex >= 2.6.4; older flex silently
    falls back to a lexer without the _32/_64 rename prefix, producing a
    library with `undefined symbol: _SCOTCHyy_NNlex` at load."""
    exe = shutil.which("flex")
    if not exe:
        return False, None
    try:
        out = subprocess.run([exe, "--version"], capture_output=True, text=True, timeout=10).stdout
    except (OSError, subprocess.SubprocessError):
        return False, None
    import re

    m = re.search(r"(\d+)\.(\d+)\.(\d+)", out)
    if not m:
        return False, out.strip()
    ver = tuple(int(x) for x in m.groups())
    return ver >= (2, 6, 4), ".".join(map(str, ver))


def _zlib_headers_ok():
    """Can we compile+link against zlib? (dev headers present)."""
    cc = _find_cc()
    if not cc:
        return False
    src = "#include <zlib.h>\nint main(void){return 0;}\n"
    with tempfile.TemporaryDirectory() as td:
        try:
            p = subprocess.run(
                [cc, "-xc", "-", "-o", os.path.join(td, "a.out"), "-lz"],
                input=src,
                text=True,
                capture_output=True,
                timeout=60,
            )
            return p.returncode == 0
        except (OSError, subprocess.SubprocessError):
            return False


def _find_cc():
    return shutil.which("gcc") or shutil.which("cc")


def preflight(parallel: bool, need_patch: bool = False):
    """Return a list[Check]. `.ok` False on any entry means do not build."""
    from .doctor import _distro_family, _mpi_install_hint

    fam = _distro_family()
    checks = []

    cc = _find_cc()
    checks.append(
        Check(
            "C compiler",
            bool(cc),
            cc or "not found",
            {
                "debian": "sudo apt install build-essential",
                "fedora": "sudo dnf install gcc make",
            }.get(fam, "install gcc/clang and make"),
        )
    )
    make = shutil.which("make")
    checks.append(Check("make", bool(make), make or "not found", "install make (build-essential / gcc make)"))

    flex_ok, flex_ver = _flex_version_ok()
    checks.append(
        Check(
            "flex >= 2.6.4",
            flex_ok,
            flex_ver or "not found",
            {"debian": "sudo apt install flex", "fedora": "sudo dnf install flex"}.get(
                fam, "install flex >= 2.6.4 (older flex breaks the lexer symbols)"
            ),
        )
    )
    bison = shutil.which("bison")
    checks.append(
        Check(
            "bison",
            bool(bison),
            bison or "not found",
            {"debian": "sudo apt install bison", "fedora": "sudo dnf install bison"}.get(fam, "install bison"),
        )
    )

    checks.append(
        Check(
            "zlib headers",
            _zlib_headers_ok(),
            "zlib.h compilable" if _zlib_headers_ok() else "zlib.h / -lz missing",
            {"debian": "sudo apt install zlib1g-dev", "fedora": "sudo dnf install zlib-devel"}.get(
                fam, "install the zlib development headers"
            ),
        )
    )

    if parallel:
        mpicc = shutil.which("mpicc")
        checks.append(Check("mpicc (for PT-Scotch)", bool(mpicc), mpicc or "not found", _mpi_install_hint()))

    if need_patch:
        patch = shutil.which("patch")
        checks.append(
            Check(
                "patch (for quickfixes)",
                bool(patch),
                patch or "not found",
                {"debian": "sudo apt install patch", "fedora": "sudo dnf install patch"}.get(
                    fam, "install GNU patch, or build with --pristine"
                ),
            )
        )

    return checks


# ---------------------------------------------------------------------------
# Failures with clear messages
# ---------------------------------------------------------------------------
class BuildError(Exception):
    """Raised for any build-scotch failure; message is user-facing."""


def _diagnose_make_output(text: str) -> str:
    """Map known Scotch build failure signatures to an actionable hint.

    Ordered most-specific first; the generic library checks look for real
    error signatures (a missing header / undefined reference), NOT merely the
    presence of `-lz`/`mpicc` in a command line — those appear in every build.
    """
    import re

    if "_SCOTCHyy" in text and "lex" in text:
        return (
            "The lexer symbols are unsuffixed — the classic sign of a flex older "
            "than 2.6.4. Install flex >= 2.6.4 and rebuild."
        )
    m = re.search(r"implicit declaration of function .(SCOTCH_[A-Za-z0-9_]+)", text)
    if m and "did you mean" in text:
        fn = m.group(1)
        return (
            f"This Scotch release's symbol-rename table is missing {fn}: under "
            "-DSCOTCH_RENAME_ALL a Fortran stub calls the unsuffixed name, which "
            "is not declared. Known upstream bug in 7.0.12 (SCOTCH_meshBuildElem). "
            "PyScotch ships a quickfix that is applied automatically — if you see "
            "this, you built with --pristine (drop it) or this version has no "
            "bundled patch yet (see `pyscotch scotch patches`); alternatively "
            f"build a known-good version such as {latest_pristine_version()}."
        )
    if "fatal error: zlib.h" in text or "undefined reference to `gz" in text:
        return "zlib development headers/library missing (install zlib1g-dev / zlib-devel)."
    if "fatal error: mpi.h" in text or "mpicc: command not found" in text:
        return "MPI toolchain problem — check that mpicc works (see the PT-Scotch preflight)."
    if "reallocarray" in text:
        return "A libc/reallocarray mismatch — unusual; please report with the log above."
    return ""


# ---------------------------------------------------------------------------
# Download + extract
# ---------------------------------------------------------------------------
def _resolve_source(version, url, sha256):
    if url is None:
        url = _GITLAB.format(v=version)
    if sha256 is None:
        sha256 = _KNOWN_VERSIONS.get(version)
    return url, sha256


def _download(url, sha256, dest: Path):
    print(f"  Downloading {url}")
    try:
        with urllib.request.urlopen(url, timeout=120) as r:  # noqa: S310 (https URL)
            data = r.read()
    except Exception as e:  # urllib raises many types
        raise BuildError(f"Download failed: {e}")

    digest = hashlib.sha256(data).hexdigest()
    if sha256 is None:
        print(
            f"  ! No pinned checksum for this version; got sha256={digest}\n"
            "    (pass --sha256 to verify, or trust this value on re-runs)"
        )
    elif digest != sha256:
        raise BuildError(
            "Checksum mismatch — refusing to build.\n"
            f"    expected {sha256}\n"
            f"    got      {digest}\n"
            "    If you trust this source (e.g. GitLab regenerated the archive), "
            "re-run with --sha256 <the-got-value>."
        )
    dest.write_bytes(data)
    print(f"  Saved {len(data) // 1024} KiB, sha256 OK")


def _extract(tarball: Path, workdir: Path) -> Path:
    print("  Extracting source")
    try:
        with tarfile.open(tarball) as tf:
            _safe_extract(tf, workdir)
    except (tarfile.TarError, OSError) as e:
        raise BuildError(f"Failed to extract {tarball.name}: {e}")
    roots = [p for p in workdir.iterdir() if p.is_dir()]
    if len(roots) != 1:
        raise BuildError(f"Unexpected archive layout: {[p.name for p in roots]}")
    return roots[0]


def _safe_extract(tf: tarfile.TarFile, dest: Path):
    """Extract, refusing members that escape dest (path traversal guard)."""
    dest = dest.resolve()
    for m in tf.getmembers():
        target = (dest / m.name).resolve()
        if not str(target).startswith(str(dest)):
            raise BuildError(f"Unsafe path in archive: {m.name}")
    tf.extractall(dest)


# ---------------------------------------------------------------------------
# Compile
# ---------------------------------------------------------------------------
def _run_make(src: Path, target: str, cflags: str, log: list):
    """Run one `make <target>` in src, streaming captured output into `log`.
    Raises BuildError with a diagnosis on failure."""
    cmd = ["make", target, f"CFLAGS={cflags}"]
    print(f"  make {target} ...")
    proc = subprocess.run(cmd, cwd=src, capture_output=True, text=True)
    log.append(f"$ {' '.join(cmd)}\n{proc.stdout}\n{proc.stderr}")
    if proc.returncode != 0:
        tail = "\n".join((proc.stdout + proc.stderr).splitlines()[-25:])
        hint = _diagnose_make_output(proc.stdout + proc.stderr)
        msg = f"`make {target}` failed (exit {proc.returncode}).\n\n--- last output ---\n{tail}"
        if hint:
            msg += f"\n\nLikely cause: {hint}"
        raise BuildError(msg)


def detect_source_version(srcroot) -> str:
    """Read the Scotch version out of a source tree (src/Makefile's
    VERSION/RELEASE/PATCHLEVEL — the same values Scotch stamps into its own
    build). Single source of truth so nobody hardcodes versions when patching
    or preparing a tree."""
    import re

    makefile = Path(srcroot) / "src" / "Makefile"
    if not makefile.is_file():
        raise BuildError(f"Not a Scotch source tree (no src/Makefile): {srcroot}")
    text = makefile.read_text()
    parts = {}
    for key in ("VERSION", "RELEASE", "PATCHLEVEL"):
        m = re.search(rf"(?m)^{key}\s*=\s*(\d+)", text)
        if m is None:
            raise BuildError(f"Could not read {key} from {makefile}")
        parts[key] = m.group(1)
    return f"{parts['VERSION']}.{parts['RELEASE']}.{parts['PATCHLEVEL']}"


def apply_patches(srcroot, version=None):
    """Apply the bundled quickfix patches to a Scotch source tree. Idempotent.

    version=None auto-detects from the tree itself, so the catalog decides
    which patches apply — a tree that needs none is a no-op. Already-applied
    patches are detected (reverse dry-run) and skipped, so the same tree can
    be prepared repeatedly. Returns the list of patch names in effect.
    """
    srcroot = Path(srcroot)
    if version is None:
        version = detect_source_version(srcroot)
    applied = []
    for fname, reason in patches_for(version):
        _apply_one_patch(srcroot, version, fname, reason, label="quickfix")
        applied.append(fname)
    return applied


def _apply_one_patch(srcroot, version, fname, reason, label):
    """Apply one bundled patch (idempotent: reverse dry-run detects applied)."""
    pf = _patches_dir() / fname
    if not pf.exists():
        raise BuildError(f"Bundled patch not found in the package: {fname}")
    probe = subprocess.run(
        ["patch", "-R", "-p1", "--dry-run", "-f", "-i", str(pf)],
        cwd=srcroot,
        capture_output=True,
    )
    if probe.returncode == 0:
        print(f"  {label.capitalize()} already applied: {fname}")
        return
    proc = subprocess.run(
        ["patch", "-p1", "-N", "-i", str(pf)],
        cwd=srcroot,
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        raise BuildError(
            f"Failed to apply bundled patch {fname} (does it match Scotch "
            f"{version}?):\n{proc.stdout}{proc.stderr}\n"
            "Build with --pristine to skip patches."
        )
    print(f"  Applied {label}: {fname}\n      ({reason})")


def apply_behavioral_patches(srcroot, names, version=None):
    """Apply the APPROVED behavioral patches (by filename) to a source tree.

    Approval happens elsewhere (_approved_behavioral / the build prompt);
    this only applies what it is handed, idempotently, and returns the names.
    """
    srcroot = Path(srcroot)
    if version is None:
        version = detect_source_version(srcroot)
    catalog = {fname: desc for fname, desc, _confirm in behavioral_patches_for(version)}
    applied = []
    for fname in names:
        if fname not in catalog:
            raise BuildError(f"Unknown behavioral patch for Scotch {version}: {fname}")
        _apply_one_patch(srcroot, version, fname, catalog[fname], label="behavioral fix")
        applied.append(fname)
    return applied


# Backwards-compatible internal name (fresh-extract path of build()).
def _apply_patches(srcroot: Path, version: str):
    return apply_patches(srcroot, version)


def prepare_source_tree(dest, source=None) -> Path:
    """Copy a Scotch source tree into a disposable directory and quickfix it.

    This is how the repo Makefile (and therefore wheel builds) compile Scotch
    without ever modifying the git submodule: the submodule stays a pristine,
    read-only reference; builds happen in the patched copy.

    A stamp file records (version, patch set); when it matches, the existing
    copy is reused so incremental rebuilds stay fast. Any mismatch — or a
    deleted stamp — wipes and re-copies. Local edits inside `source` do NOT
    propagate to an up-to-date copy: delete `dest` (or run `make clean-scotch`)
    to force a refresh.
    """
    source = Path(source) if source is not None else _repo_submodule_dir()
    dest = Path(dest)
    version = detect_source_version(source)
    patch_names = [fname for fname, _ in patches_for(version)]
    stamp_value = f"{version}:{','.join(patch_names)}"
    stamp = dest / ".pyscotch-prepared"
    if stamp.is_file() and stamp.read_text().strip() == stamp_value:
        print(f"  Patched source copy up to date (Scotch {version}): {dest}")
        return dest
    if dest.exists():
        shutil.rmtree(dest)
    shutil.copytree(source, dest, ignore=shutil.ignore_patterns(".git"))
    apply_patches(dest, version)
    stamp.write_text(stamp_value + "\n")
    print(f"  Prepared patched Scotch {version} source copy: {dest}")
    return dest


def _repo_submodule_dir() -> Path:
    sub = Path(__file__).resolve().parents[1] / "external" / "scotch"
    if not (sub / "src" / "Makefile").is_file():
        raise BuildError(f"Scotch submodule not found at {sub} — run `git submodule update --init --recursive` first.")
    return sub


def cmd_patch(args):
    """CLI: apply the bundled quickfixes to an existing source tree."""
    try:
        names = apply_patches(args.srcdir)
        if not names:
            version = detect_source_version(args.srcdir)
            print(f"  No quickfixes needed for Scotch {version}.")
    except BuildError as e:
        print(f"\nError: {e}", file=sys.stderr)
        return 1
    return 0


def cmd_prepare(args):
    """CLI: copy + quickfix a source tree into a disposable build dir."""
    try:
        prepare_source_tree(args.dest, source=args.source)
    except BuildError as e:
        print(f"\nError: {e}", file=sys.stderr)
        return 1
    return 0


def _build_libs(src: Path, bits: int, parallel: bool, cc: str, mpicc: str) -> Path:
    """Compile Scotch in `src`; return the dir holding the built .so files."""
    (src / "src" / "Makefile.inc").write_text(_makefile_inc(cc, mpicc))
    suffix = f"_{bits}"
    cflags = _BASE_CFLAGS + (" -DINTSIZE64" if bits == 64 else "")
    cflags += f" -DSCOTCH_NAME_SUFFIX={suffix} -DSCOTCH_RENAME_ALL"

    srcdir = src / "src"
    log = []
    # realclean is best-effort (fresh tree has nothing to clean)
    subprocess.run(["make", "realclean"], cwd=srcdir, capture_output=True, text=True)
    _run_make(srcdir, "libscotch", cflags, log)
    if parallel:
        _run_make(srcdir, "libptscotch", cflags, log)

    libout = src / "lib"
    if not (libout / "libscotch.so").exists():
        raise BuildError(
            "Build reported success but libscotch.so is missing.\n"
            f"    Looked in {libout}\n--- log tail ---\n" + "\n".join(log)[-1500:]
        )
    return libout


def _compile_compat(dest_lib: Path, cc: str):
    """Compile the FILE*/error-capture shim next to the built libs."""
    src = Path(__file__).parent / "native" / "file_compat.c"
    out = dest_lib / "libpyscotch_compat.so"
    p = subprocess.run(
        [cc, "-shared", "-fPIC", "-O2", "-o", str(out), str(src)],
        capture_output=True,
        text=True,
    )
    if p.returncode != 0:
        raise BuildError(f"Failed to compile the compat shim:\n{p.stderr}")


# ---------------------------------------------------------------------------
# Orchestration
# ---------------------------------------------------------------------------
def build(version, bits, parallel, url=None, sha256=None, force=False, pristine=False, behavioral=()):
    """Full build pipeline. Returns the build key on success.

    behavioral: APPROVED behavioral patch filenames (see _approved_behavioral)
    — never resolved here, so library callers can't trigger a prompt mid-build.
    """
    if platform.system() != "Linux":
        raise BuildError(
            f"scotch build currently supports Linux only (this is {platform.system()}). "
            "On macOS/Windows use conda-forge scotch/ptscotch, or a system package."
        )

    key = _store.make_key(version, bits, parallel)
    dest = _store.build_dir(key)
    if dest.exists() and not force:
        if _store.has_lib(key, parallel):
            print(f"Build {key} already exists (use --force to rebuild).")
            return key
        shutil.rmtree(dest)  # incomplete leftover

    quickfixes = [] if pristine else patches_for(version)
    behavioral = [] if pristine else list(behavioral)

    # 1. Preflight — hard stop before any network/compile.
    print(f"Preflight for {key}:")
    checks = preflight(parallel, need_patch=bool(quickfixes or behavioral))
    _print_checks(checks)
    failed = [c for c in checks if not c.ok]
    if failed:
        lines = "\n".join(f"  - {c.name}: {c.fix}" for c in failed)
        raise BuildError("Missing build prerequisites. Install them and retry:\n" + lines)

    if pristine and patches_for(version):
        print(
            f"  ! --pristine: NOT applying {len(patches_for(version))} bundled quickfix(es); "
            "this version may fail to build."
        )

    cc = _find_cc()
    mpicc = shutil.which("mpicc") or "mpicc"
    url, sha256 = _resolve_source(version, url, sha256)

    _store.cache_dir().mkdir(parents=True, exist_ok=True)
    tarball = _store.cache_dir() / f"scotch-v{version}.tar.gz"

    with tempfile.TemporaryDirectory(prefix="pyscotch-build-") as td:
        work = Path(td)
        _download(url, sha256, tarball)
        srcroot = _extract(tarball, work)
        applied = [] if pristine else _apply_patches(srcroot, version)
        fixes = apply_behavioral_patches(srcroot, behavioral, version) if behavioral else []
        print(f"Building Scotch {version} ({bits}-bit, {'parallel' if parallel else 'sequential'})")
        libout = _build_libs(srcroot, bits, parallel, cc, mpicc)

        # 4. Stage into the store.
        libdir = _store.build_lib_dir(key)
        if libdir.exists():
            shutil.rmtree(libdir)
        libdir.mkdir(parents=True)
        for so in libout.glob("lib*scotch*.so"):
            shutil.copy2(so, libdir / so.name)
        _compile_compat(libdir, cc)
        # Behavioral records carry a prefix so `scotch list` can tell the
        # classes apart when reading the store back.
        _store.write_patches(key, applied + [f"behavioral:{n}" for n in fixes])

    tag = f"  [quickfix: {', '.join(applied)}]" if applied else ""
    if fixes:
        tag += f"  [behavioral fix: {', '.join(fixes)}]"
    print(f"\n✓ Built {key}  ->  {libdir}{tag}")
    return key


# ---------------------------------------------------------------------------
# CLI handlers
# ---------------------------------------------------------------------------
def _print_checks(checks):
    for c in checks:
        mark = "✓" if c.ok else "✗"
        print(f"  {mark} {c.name:<22} {c.detail}")


def cmd_build(args):
    parallel = _resolve_parallel(args)
    version = args.version or latest_version()
    if args.version is None:
        print(f"No version given — using the latest recommended release: {version}")
        for skipped, why in sorted(_SKIPPED_VERSIONS.items(), key=lambda kv: _version_key(kv[0])):
            if _version_key(skipped) > _version_key(version):
                print(
                    f"  (Scotch {skipped} exists but is skipped: {why}.\n"
                    f"   Build it explicitly with `pyscotch scotch build {skipped}` if you want it.)"
                )
    # Behavioral patches are resolved HERE, before any download/compile, so
    # the confirmation prompt comes first and build() itself never prompts.
    behavioral = _approved_behavioral(
        version,
        pristine=args.pristine,
        auto_allow=getattr(args, "auto_allow_behavioral", False),
    )
    try:
        key = build(
            version,
            bits=int(args.int_size),
            parallel=parallel,
            url=args.url,
            sha256=args.sha256,
            force=args.force,
            pristine=args.pristine,
            behavioral=behavioral,
        )
    except BuildError as e:
        print(f"\nError: {e}", file=sys.stderr)
        return 1
    if args.use:
        _store.set_default_key(key)
        print(f"Set {key} as the default (PyScotch will now load it).")
    else:
        print(f"Run `pyscotch scotch use {key}` to make it the default.")
    return 0


def _resolve_parallel(args):
    """--parallel / --sequential explicit; otherwise ask (no surprise)."""
    if args.parallel:
        return True
    if args.sequential:
        return False
    # Interactive prompt; default sequential if not a TTY.
    if not sys.stdin.isatty():
        print("No --parallel/--sequential given and not a TTY; defaulting to sequential.")
        return False
    ans = input("Build parallel PT-Scotch too (needs MPI)? [y/N] ").strip().lower()
    return ans in ("y", "yes")


def cmd_list(args):
    keys = _store.list_keys()
    default = _store.get_default_key()
    if not keys:
        print("No locally built Scotch. Build one with `pyscotch scotch build`.")
        return 0
    print("Locally built Scotch libraries:")
    for k in keys:
        info = _store.parse_key(k)
        mark = "*" if k == default else " "
        variant = "parallel" if info["parallel"] else "sequential"
        recs = _store.read_patches(k)
        fix = "  [quickfix]" if any(not r.startswith("behavioral:") for r in recs) else ""
        if any(r.startswith("behavioral:") for r in recs):
            fix += "  [behavioral fix]"
        print(f" {mark} {k:<20} {info['bits']}-bit {variant:<10} {_store.build_lib_dir(k)}{fix}")
    if default:
        print("\n* = default (loaded when its width/variant matches the run).")
    else:
        print("\nNo default set. `pyscotch scotch use <key>` to pick one.")
    return 0


def cmd_patches(args):
    """List the bundled patches (quickfix and behavioral) per version."""
    if not _PATCHES and not _BEHAVIORAL_PATCHES:
        print("No bundled patches.")
        return 0
    if _PATCHES:
        print("Bundled Scotch quickfix patches (applied automatically on build):")
        for version, patches in sorted(_PATCHES.items()):
            for fname, reason in patches:
                present = (_patches_dir() / fname).exists()
                mark = " " if present else "!"
                print(f" {mark} {version}: {fname}")
                print(f"       {reason}")
    if _BEHAVIORAL_PATCHES:
        print(
            "\nBundled BEHAVIORAL patches (change results, never applied "
            "silently:\nconfirmed at build time, or pre-approved with "
            "--auto-allow-behavioral-patches):"
        )
        for version, patches in sorted(_BEHAVIORAL_PATCHES.items()):
            for fname, description, confirm in patches:
                present = (_patches_dir() / fname).exists()
                mark = " " if present else "!"
                ask = "" if confirm else " (pre-approved: no confirmation needed)"
                print(f" {mark} {version}: {fname}{ask}")
                print(f"       {description}")
    print("\nBuild with --pristine to skip them (upstream may then fail to compile).")
    return 0


def cmd_use(args):
    if _store.parse_key(args.key) is None or not _store.build_dir(args.key).is_dir():
        print(f"Error: no such build '{args.key}'. See `pyscotch scotch list`.", file=sys.stderr)
        return 1
    _store.set_default_key(args.key)
    print(f"Default set to {args.key}.")
    return 0


def cmd_rm(args):
    d = _store.build_dir(args.key)
    if not d.is_dir():
        print(f"Error: no such build '{args.key}'.", file=sys.stderr)
        return 1
    if _store.get_default_key() == args.key:
        _store.clear_default()
        print("(was the default; default cleared)")
    shutil.rmtree(d)
    print(f"Removed {args.key}.")
    return 0
