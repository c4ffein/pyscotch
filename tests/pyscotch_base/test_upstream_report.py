"""The upstream report generator (scripts/gen_upstream_report.py): data hygiene and HTML safety.

No browser is needed: these cover `ingest` and the HTML/email rendering, not the PDF step."""

import importlib.util
import json
from pathlib import Path

import pytest

pytest.importorskip("jinja2")

_SPEC = importlib.util.spec_from_file_location(
    "gen_upstream_report", Path(__file__).resolve().parents[2] / "scripts" / "gen_upstream_report.py"
)
gur = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(gur)

REVIEW_TITLE = "REVIEW'S OWN TITLE, MUST NEVER SURVIVE"


def _finding(fid="COR-01", status="fixed-in-7.0.17", evidence="plain", **kw):
    return {
        "id": fid,
        "title": REVIEW_TITLE,
        "claimed_severity": "High",
        "status": status,
        "method": "reproduced",
        "location_7_0_17": "src/libscotch/x.c:1",
        "evidence": evidence,
        "upstream_change": "",
        "review_accuracy": "accurate",
        "fix_options": [
            {"label": "A (preferred)", "summary": "s", "patch_sketch": "", "tradeoffs": "", "preferred": True}
        ],
        "notes": "",
        **kw,
    }


@pytest.fixture
def data_dir(tmp_path):
    src = tmp_path / "src"
    src.mkdir()
    (src / "COR.json").write_text(
        json.dumps(
            [
                _finding(
                    evidence="ran /tmp/claude-1000/-home-x/abc/scratchpad/work/COR/t in /home/dev/workspace/pyscotch/x"
                )
            ]
        )
    )
    (src / "COR.enrich.json").write_text(
        json.dumps([{"id": "COR-01", "our_title": "Our own words", "needs": "", "needs_note": ""}])
    )
    (src / "COR.new.json").write_text(
        json.dumps(
            [
                {
                    "local_id": "PS-COR-1",
                    "our_title": "New one",
                    "severity": "low",
                    "status": "still-present",
                    "method": "source-read",
                    "location_7_0_17": "a.c:2",
                    "evidence": "e",
                    "related_review_ids": [],
                    "fix_options": [],
                }
            ]
        )
    )
    dest = tmp_path / "data"
    gur.ingest("7.0.17", src, dest)
    return dest


def test_ingest_drops_the_review_title_and_keeps_ours(data_dir):
    text = (data_dir / "findings.json").read_text()
    assert REVIEW_TITLE not in text
    f = json.loads(text)["findings"][0]
    assert f["our_title"] == "Our own words"
    assert "title" not in f


def test_ingest_scrubs_local_paths_and_normalises_status_and_labels(data_dir):
    d = json.loads((data_dir / "findings.json").read_text())
    f = d["findings"][0]
    assert "/tmp/claude" not in f["evidence"] and "/home/dev" not in f["evidence"]
    assert f["status"] == "fixed"  # "fixed-in-7.0.17" is canonicalised
    assert f["fix_options"][0]["label"] == "A"  # the duplicated "(preferred)" is dropped
    assert d["new"][0]["local_id"] == "PS-COR-1"


def test_title_missing_from_enrichment_is_none_not_the_review_title(tmp_path):
    src = tmp_path / "s"
    src.mkdir()
    (src / "GRA.json").write_text(json.dumps([_finding("GRA-01")]))
    gur.ingest("7.0.17", src, tmp_path / "d")
    assert json.loads((tmp_path / "d" / "findings.json").read_text())["findings"][0]["our_title"] is None


def test_html_escapes_evidence(data_dir):
    """Regression: select_autoescape(["html"]) does not match 'report.html.j2', so raw '<input ...>' from a
    finding's evidence became a real tag (and crashed the PDF renderer)."""
    d = json.loads((data_dir / "findings.json").read_text())
    d["findings"][0]["evidence"] = (
        "usage: [<input pattern header file> [<output header file>]] <script>alert(1)</script>"
    )
    (data_dir / "findings.json").write_text(json.dumps(d))
    gur.build(data_dir, want_pdf=False)
    html = (data_dir / "out" / "report.html").read_text()
    assert "<input pattern header file>" not in html and "<script>alert(1)" not in html
    assert "&lt;input pattern header file&gt;" in html


def test_stylesheets_are_not_escaped(data_dir):
    gur.build(data_dir, want_pdf=False)
    html = (data_dir / "out" / "report.html").read_text()
    assert "&#39;Inter&#39;" not in html and "font-family:'Inter'" in html


def test_pdf_source_has_no_font_face_and_email_names_the_credit(data_dir):
    gur.build(data_dir, want_pdf=False)
    out = data_dir / "out"
    assert "@font-face" not in (out / ".report-pdf-src.html").read_text()
    email = (out / "email.txt").read_text()
    assert email.startswith("DRAFT") and "Robert Perry" in email


def test_trunc_cuts_at_word_boundary():
    assert gur.trunc("alpha beta gamma", 12) == "alpha beta …"
    assert gur.trunc("short", 50) == "short"


def test_index_lists_every_finding_and_every_link_resolves(data_dir):
    import re

    gur.build(data_dir, want_pdf=False)
    html = (data_dir / "out" / "report.html").read_text()
    ids = set(re.findall(r'id="([^"]+)"', html))
    links = re.findall(r'href="#([^"]+)"', html)
    assert not [t for t in links if t not in ids], "dangling anchors"
    index = html[html.index('id="index"') :]
    index = index[: index.index("<h2", 10)]
    assert 'href="#COR-01"' in index and 'href="#PS-COR-1"' in index  # every finding, incl. our own, is indexed
    assert "report-full" not in html  # one document now


def test_patch_sketches_are_collapsible(data_dir):
    d = json.loads((data_dir / "findings.json").read_text())
    d["findings"][0]["fix_options"][0]["patch_sketch"] = "if (p != NULL) free (p);"
    (data_dir / "findings.json").write_text(json.dumps(d))
    gur.build(data_dir, want_pdf=False)
    assert (
        "<details><summary>patch sketch</summary><pre>if (p != NULL) free (p);</pre></details>"
        in (data_dir / "out" / "report.html").read_text()
    )


def test_build_refuses_findings_without_our_own_title(tmp_path):
    src = tmp_path / "s"
    src.mkdir()
    (src / "GRA.json").write_text(json.dumps([_finding("GRA-01")]))
    gur.ingest("7.0.17", src, tmp_path / "d")
    with pytest.raises(SystemExit, match="no title in our own words"):
        gur.build(tmp_path / "d", want_pdf=False)
    gur.build(tmp_path / "d", want_pdf=False, allow_pending=True)  # an explicit draft is still possible


# --- merge-audit: overlay, duplicate patches, combined series ---------------------------------------------
def _git(*args, cwd):
    import subprocess

    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, check=True).stdout


def _repo_with_patches(tmp_path, conflicting=False):
    """A tiny 'scotch' repo tagged v7.0.17 and a work dir with two groups of patches.

    G01/0001 and G02/0001 are the same fix (identical content); G02/0002 touches another line, so the series applies
    only with a 3-way merge after G01's patch; with `conflicting`, G02/0002 instead rewrites G01's line differently."""
    import subprocess

    repo = tmp_path / "scotch"
    repo.mkdir()
    g = ["git", "-c", "init.defaultBranch=main"]
    subprocess.run(g + ["init", "-q"], cwd=repo, check=True)
    _git("config", "user.name", "t", cwd=repo)
    _git("config", "user.email", "t@t", cwd=repo)
    src = repo / "src"
    src.mkdir()
    (src / "a.c").write_text("line1\nline2\nline3\nline4\nline5\n")
    _git("add", ".", cwd=repo)
    _git("commit", "-q", "-m", "base", cwd=repo)
    _git("tag", "v7.0.17", cwd=repo)
    work = tmp_path / "work"

    def group(name, edits, ids):
        _git("checkout", "-q", "-b", name, "v7.0.17", cwd=repo)
        for n, (text, subject) in enumerate(edits, 1):
            (src / "a.c").write_text(text)
            _git("commit", "-q", "-am", subject, cwd=repo)
        out = work / name / "patches"
        out.mkdir(parents=True)
        _git("format-patch", "-q", "-o", str(out), "v7.0.17", cwd=repo)
        files = sorted(str(p) for p in out.glob("*.patch"))
        (work / name / "audit.json").write_text(
            json.dumps(
                [
                    {
                        "id": i,
                        "our_title": "t",
                        "status": "still-present",
                        "method": "ran",
                        "severity": "low",
                        "fix_options": [],
                        "patch_files": [files[k]],
                    }
                    for k, i in enumerate(ids)
                ]
            )
        )
        (work / name / "extra.json").write_text(
            json.dumps(
                [
                    {
                        "local_id": f"PS2-{name}-1",
                        "our_title": "x",
                        "severity": "info",
                        "status": "still-present",
                        "method": "source-read",
                        "fix_options": [],
                        "patch_files": [],
                    }
                ]
            )
        )
        _git("checkout", "-q", "v7.0.17", cwd=repo)

    fix1 = "LINE1\nline2\nline3\nline4\nline5\n"
    group("G01", [(fix1, "Bugfix: the first line")], ["COR-01"])
    if conflicting:  # G02 rewrites the line G01 changed, from the pristine base: no 3-way merge can resolve that
        group("G02", [("other1\nline2\nline3\nline4\nline5\n", "Bugfix: the other line")], ["COR-02"])
    else:
        second = "LINE1\nline2\nline3\nline4\nLINE5 differently\n"
        group("G02", [(fix1, "Bugfix: the first line"), (second, "Bugfix: the other line")], ["COR-02", "PS-COR-1"])
    return repo, work


def _ingest_two(tmp_path):
    src = tmp_path / "src"
    src.mkdir()
    (src / "COR.json").write_text(json.dumps([_finding("COR-01"), _finding("COR-02"), _finding("COR-03")]))
    (src / "COR.enrich.json").write_text(
        json.dumps([{"id": i, "our_title": "w"} for i in ("COR-01", "COR-02", "COR-03")])
    )
    (src / "COR.new.json").write_text(
        json.dumps(
            [
                {
                    "local_id": "PS-COR-1",
                    "our_title": "n",
                    "severity": "low",
                    "status": "still-present",
                    "method": "source-read",
                    "location_7_0_17": "a.c:2",
                    "evidence": "e",
                    "related_review_ids": [],
                    "fix_options": [],
                }
            ]
        )
    )
    dest = tmp_path / "data"
    gur.ingest("7.0.17", src, dest)
    return dest


def test_merge_audit_flags_identical_patches_and_exports_one_combined_series(tmp_path, capsys):
    repo, work = _repo_with_patches(tmp_path)
    dest = _ingest_two(tmp_path)
    gur.merge_audit(work, dest, check_apply=repo)
    data = json.loads((dest / "findings.json").read_text())
    series = data["series"]
    assert [s["file"].split("/")[1] for s in series] == ["G01", "G02", "G02"]
    assert "duplicate_of" not in series[0] and series[1]["duplicate_of"] == series[0]["file"]
    assert series[0]["ids"] == ["COR-01", "COR-02"], "the kept patch carries the ids of its duplicate"
    assert data["combined"]["count"] == 2 and data["combined"]["plain_apply"] and not data["combined"]["conflicts"]
    assert sorted(p.name for p in (dest / "series").glob("*.patch")) == [
        series[0]["combined_file"].split("/")[1],
        series[2]["combined_file"].split("/")[1],
    ]
    assert "combined_file" not in series[1]
    out = capsys.readouterr().out
    assert "2 of 2 distinct patches apply" in out and "plain `git am` on a fresh clone: OK" in out
    assert "1 not yet" in out and "COR-03" in out, "PS2 extras are not counted as unaudited items"
    by_id = {f["id"]: f for f in data["findings"]}
    assert by_id["COR-01"]["group"] == "G01" and by_id["COR-02"]["status"] == "still-present"
    assert {n["local_id"] for n in data["new"]} == {"PS-COR-1", "PS2-G01-1", "PS2-G02-1"}
    assert next(n for n in data["new"] if n["local_id"] == "PS-COR-1")["group"] == "G02", (
        "first-pass PS-* items get audited too"
    )


def test_merge_audit_reports_a_real_conflict_and_exports_nothing(tmp_path, capsys):
    repo, work = _repo_with_patches(tmp_path, conflicting=True)
    dest = _ingest_two(tmp_path)
    gur.merge_audit(work, dest, check_apply=repo)
    data = json.loads((dest / "findings.json").read_text())
    assert data["combined"]["count"] == 0 and not data["combined"]["plain_apply"]
    assert [c["file"] for c in data["combined"]["conflicts"]] == [data["series"][1]["file"]]
    assert data["combined"]["conflicts"][0]["on"] == ["src/a.c"]
    assert not (dest / "series").exists()
    assert "DOES NOT APPLY" in capsys.readouterr().out


def test_merge_audit_is_idempotent(tmp_path):
    repo, work = _repo_with_patches(tmp_path)
    dest = _ingest_two(tmp_path)
    gur.merge_audit(work, dest, check_apply=repo)
    first = json.loads((dest / "findings.json").read_text())
    gur.merge_audit(work, dest, check_apply=repo)
    second = json.loads((dest / "findings.json").read_text())
    assert first == second


def test_patch_subject_unfolds_continuation_lines(tmp_path):
    p = tmp_path / "0001-x.patch"
    p.write_text(
        "From abc\nSubject: [PATCH 3/9] Bugfix: a very long subject that git\n folded onto a second line\n\nbody\n"
    )
    assert gur._patch_subject(p) == "Bugfix: a very long subject that git folded onto a second line"


def test_build_renders_the_combined_series_and_marks_duplicates(tmp_path):
    repo, work = _repo_with_patches(tmp_path)
    dest = _ingest_two(tmp_path)
    gur.merge_audit(work, dest, check_apply=repo)
    gur.build(dest, want_pdf=False, allow_pending=True, internal=False)
    html = (dest / "out" / "report.html").read_text()
    assert "2 distinct commits" in html and "one series" in html and 'href="series/' in html
    assert "same fix as" in html, "the duplicate row says which patch it repeats"
    email = (dest / "out" / "email.txt").read_text()
    assert "2 of the fixes are attached" in email


def test_merge_audit_order_file_puts_named_groups_first_and_is_recorded(tmp_path):
    repo, work = _repo_with_patches(tmp_path)
    dest = _ingest_two(tmp_path)
    order = tmp_path / "order.txt"
    order.write_text("# apply G02 before G01\nG02\n")
    gur.merge_audit(work, dest, check_apply=repo, order_file=order)
    data = json.loads((dest / "findings.json").read_text())
    assert data["audited_groups"] == ["G02", "G01"]
    assert [s["file"].split("/")[1] for s in data["series"]] == ["G02", "G02", "G01"]
    assert data["series"][2]["duplicate_of"] == data["series"][0]["file"], "the kept copy is now G02's"
    assert data["combined"]["count"] == 2 and data["combined"]["plain_apply"]
    order.write_text("G99\n")
    with pytest.raises(SystemExit):
        gur.merge_audit(work, dest, check_apply=repo, order_file=order)


def test_merge_audit_exports_groups_per_version_and_reproducers_outside_it(tmp_path):
    repo, work = _repo_with_patches(tmp_path)
    for g, fid in (("G01", "COR-01"), ("G02", "COR-02")):
        (work / g / "SUMMARY.md").write_text(f"# {g}\n")
        r = work / g / "repro"
        (r / fid).mkdir(parents=True)
        (r / fid / "README").write_text("run ../common/drv\n")
        (r / fid / "drv.c").write_text("int main(void) { return 0; }\n")
        (r / fid / "core.1234").write_bytes(b"\0" * 64)  # a core dump: never exported
        (r / "common").mkdir()
        (r / "common" / "fi.h").write_text("/* shared harness */\n")
    dest = _ingest_two(tmp_path)
    repro_root = tmp_path / "repro"
    gur.merge_audit(work, dest, repro_root=repro_root)
    data = json.loads((dest / "findings.json").read_text())
    assert sorted(p.name for p in (dest / "groups" / "G01").iterdir()) == ["SUMMARY.md", "audit.json", "extra.json"]
    assert (repro_root / "G01" / "COR-01" / "drv.c").is_file() and (repro_root / "G01" / "common" / "fi.h").is_file()
    assert not (repro_root / "G01" / "COR-01" / "core.1234").exists()
    assert not (dest / "repro").exists() and not (dest / "audit").exists(), "reproducers never live in a version dir"
    by_id = {f["id"]: f for f in data["findings"]}
    assert by_id["COR-01"]["repro"] == "G01/COR-01" and by_id["COR-02"]["repro"] == "G02/COR-02"
    assert "repro" not in by_id["COR-03"]


def test_merge_audit_keeps_one_finding_per_id_when_several_groups_record_it(tmp_path):
    repo, work = _repo_with_patches(tmp_path)
    # G02 records the same new defect as G01 (forwarded leads do that) and re-audits G01's lead
    extra = json.loads((work / "G02" / "extra.json").read_text())
    extra[0]["local_id"] = "PS2-G01-1"
    extra[0]["our_title"] = "G02's view"
    (work / "G02" / "extra.json").write_text(json.dumps(extra))
    audit = json.loads((work / "G02" / "audit.json").read_text())
    second = dict(audit[0], id="COR-01", our_title="G02's view of COR-01")
    (work / "G02" / "audit.json").write_text(json.dumps(audit + [second]))
    dest = _ingest_two(tmp_path)
    gur.merge_audit(work, dest)
    data = json.loads((dest / "findings.json").read_text())
    ids = [f.get("id") or f.get("local_id") for f in data["findings"] + data["new"]]
    assert len(ids) == len(set(ids)), "one entry per id"
    new = {n["local_id"]: n for n in data["new"]}
    assert new["PS2-G01-1"]["group"] == "G01" and [v["group"] for v in new["PS2-G01-1"]["also"]] == ["G02"]
    cor01 = next(f for f in data["findings"] if f["id"] == "COR-01")
    assert cor01["group"] == "G01" and cor01["also"][0]["our_title"] == "G02's view of COR-01"
    assert set(cor01["also"][0]["patch_files"]) <= set(cor01["patch_files"]), "patches of every view are kept"


def test_carry_then_merge_adds_a_version_column_and_keeps_untouched_kits(tmp_path):
    repo, work = _repo_with_patches(tmp_path)
    (work / "G01" / "repro" / "COR-01").mkdir(parents=True)
    (work / "G01" / "repro" / "COR-01" / "old.c").write_text("/* 7.0.17 kit */\n")
    dest17 = _ingest_two(tmp_path)
    repro_root = tmp_path / "repro"
    gur.merge_audit(work, dest17, repro_root=repro_root)
    (dest17 / "meta.json").write_text(json.dumps({"review": {"author": "R"}, "previous": {"version": "7.0.16"}}))
    dest18 = tmp_path / "data18"
    gur.carry("7.0.18", dest17, dest18)
    with pytest.raises(SystemExit):
        gur.carry("7.0.17", dest17, tmp_path / "older")
    assert json.loads((dest18 / "meta.json").read_text())["previous"]["version"] == "7.0.17"
    # the 7.0.18 round: G01 audits COR-01 again, with a 7.0.18 location and a review of upstream's fix
    work18 = tmp_path / "work18"
    for g in ("G01", "G02"):
        (work18 / g).mkdir(parents=True)
        audit = json.loads((work / g / "audit.json").read_text())
        for a in audit:
            a.pop("location_7_0_17", None)
            a["location_7_0_18"] = "a.c:9"
            a["status"] = "fixed" if a["id"] == "COR-01" else a["status"]
            a["upstream_fix_review"] = {"commit": "abc", "verdict": "correct", "details": "d"}
            a["patch_files"] = []
        (work18 / g / "audit.json").write_text(json.dumps(audit))
        extra = json.loads((work / g / "extra.json").read_text())
        (work18 / g / "extra.json").write_text(json.dumps(extra if g == "G02" else []))
    (work18 / "G01" / "repro" / "COR-01").mkdir(parents=True)
    (work18 / "G01" / "repro" / "COR-01" / "new.c").write_text("/* 7.0.18 kit */\n")
    (work18 / "G01" / "extra.json").write_text(
        json.dumps([{"local_id": "PS3-G01-1", "our_title": "n", "status": "still-present", "location_7_0_18": "b.c:1"}])
    )
    gur.merge_audit(work18, dest18, repro_root=repro_root)
    data = json.loads((dest18 / "findings.json").read_text())
    cor01 = next(f for f in data["findings"] if f["id"] == "COR-01")
    assert cor01["history"]["7.0.17"] == "still-present" and cor01["history"]["7.0.18"] == "fixed"
    assert cor01["location"] == "a.c:9" and cor01["upstream_fix_review"]["verdict"] == "correct"
    new = {n["local_id"]: n for n in data["new"]}
    assert new["PS3-G01-1"]["location"] == "b.c:1" and new["PS3-G01-1"]["history"] == {"7.0.18": "still-present"}
    assert "PS2-G01-1" in new, "a further defect from the previous version is carried even if no group re-records it"
    assert (repro_root / "G01" / "COR-01" / "old.c").is_file(), "kits are updated in place, not replaced"
    assert (repro_root / "G01" / "COR-01" / "new.c").is_file()


def test_merge_audit_keeps_a_patch_cited_by_another_group_in_its_own_folder(tmp_path):
    repo, work = _repo_with_patches(tmp_path)
    audit = json.loads((work / "G02" / "audit.json").read_text())
    g01_patch = sorted((work / "G01" / "patches").glob("*.patch"))[0]
    audit[0]["patch_files"] = audit[0]["patch_files"] + [str(g01_patch)]
    (work / "G02" / "audit.json").write_text(json.dumps(audit))
    dest = _ingest_two(tmp_path)
    gur.merge_audit(work, dest)
    own = sorted(p.name for p in (work / "G02" / "patches").glob("*.patch"))
    assert sorted(p.name for p in (dest / "patches" / "G02").glob("*.patch")) == own, "no stray copy in G02's folder"
    f = next(f for f in json.loads((dest / "findings.json").read_text())["findings"] if f["id"] == audit[0]["id"])
    assert f"patches/G01/{g01_patch.name}" in f["patch_files"]


# ---------------------------------------------------------------------------
# The committed 7.0.18 data: what the Tracker renders must be internally consistent.
# ---------------------------------------------------------------------------
REPORT_718 = Path(__file__).resolve().parents[2] / "upstream" / "reports" / "7.0.18"

_FIX_SPEC = importlib.util.spec_from_file_location(
    "gen_upstream_fixes", Path(__file__).resolve().parents[2] / "scripts" / "gen_upstream_fixes.py"
)
guf = importlib.util.module_from_spec(_FIX_SPEC)
_FIX_SPEC.loader.exec_module(guf)


def _committed_718():
    if not (REPORT_718 / "findings.json").is_file():
        pytest.skip("no committed 7.0.18 report")
    return json.loads((REPORT_718 / "findings.json").read_text())


def test_every_committed_finding_says_whether_it_was_re_checked():
    """A finding without an independent_review entry would look unreviewed: say so explicitly instead."""
    data = _committed_718()
    for f in data["findings"] + data["new"]:
        ir = f.get("independent_review")
        assert ir and ir.get("verdict"), f"{f.get('id') or f.get('local_id')} has no independent_review verdict"
        assert ir["verdict"] in {"confirmed", "overstated", "wrong", "unverified", "understated", "not-reviewed"}
        assert ir.get("method") in {"ran", "source-read", "not-checked"}


def test_committed_series_matches_its_files_and_is_recorded_as_plain_apply():
    data = _committed_718()
    series = data["series"]
    assert data["combined"]["count"] == len(series) == len(list((REPORT_718 / "series").glob("*.patch")))
    nums = [Path(s["combined_file"]).name[:4] for s in series]
    assert nums == [f"{i:04d}" for i in range(1, len(series) + 1)], "series numbers must be contiguous"
    for s in series:
        assert (REPORT_718 / s["combined_file"]).is_file() and (REPORT_718 / s["file"]).is_file()
    ids = {f.get("id") or f.get("local_id") for f in data["findings"] + data["new"]}
    for f in data["findings"] + data["new"]:
        for p in f.get("patch_files") or []:
            assert (REPORT_718 / p).is_file(), p
    for s in series:
        assert set(s["ids"]) <= ids, s["ids"]


def test_upstream_fixes_data_refers_only_to_known_findings_and_patches():
    path = REPORT_718 / "upstream_fixes.json"
    if not path.is_file():
        pytest.skip("no upstream_fixes.json")
    fixes = json.loads(path.read_text())
    data = _committed_718()
    ids = {f.get("id") or f.get("local_id") for f in data["findings"] + data["new"]}
    series = {s["combined_file"] for s in data["series"]}
    assert set(fixes["patch_applicability"]) == series, "applicability must be recomputed when the series changes"
    for c in fixes["commits"]:
        for t in c["targets"]:
            assert t["id"] in ids
            assert t["verdict"] in {"correct", "incomplete", "wrong", "unrelated", ""}
            for sp in t["series_patches"]:
                assert sp["combined_file"] in series
    for a in fixes["patch_applicability"].values():
        assert a["applies_alone"] or a["needs"], "a patch that does not apply alone must name what it needs"


def test_commit_classification_and_report_credit():
    assert guf.classify("Style fix") == "style"
    assert guf.classify("Generate documentation for v7.0.18") == "release"
    assert guf.classify("Bugfix: x [report R. Perry]") == "fix"
    m = guf.CREDIT.search("Set tighter boundary [completes scotch@c5baef93; report R. Perry]")
    assert m and m.group(1) == "R. Perry"


def test_committed_findings_do_not_guess_the_maintainers_pronouns():
    """Nobody told us the maintainer's pronouns: the texts say 'upstream' or 'the maintainer', never he/his/him."""
    import re

    data = _committed_718()
    pattern = re.compile(r"\b(he|his|him|himself)\b", re.IGNORECASE)

    def walk(o, where):
        if isinstance(o, dict):
            for k, v in o.items():
                yield from walk(v, f"{where}/{k}")
        elif isinstance(o, list):
            for v in o:
                yield from walk(v, where)
        elif isinstance(o, str) and pattern.search(o):
            yield where

    bad = sorted(set(walk(data["findings"] + data["new"], "")))
    assert not bad, f"gendered pronouns in: {bad}"


_RT_SPEC = importlib.util.spec_from_file_location(
    "review_text", Path(__file__).resolve().parents[2] / "scripts" / "review_text.py"
)
rt = importlib.util.module_from_spec(_RT_SPEC)
_RT_SPEC.loader.exec_module(rt)


def test_review_text_becomes_markdown_without_losing_a_character():
    src = (
        "Right: the check is unconditional (arch_sub.c:396). Wrong: (1) it frees termtab twice: 'sub 2 0 99 cmplt 4' "
        "-> 'AddressSanitizer: double-free'. Incomplete: (2) size 2*0-1 < 0 for bin_<tree>/x."
    )
    md = rt.to_markdown(src)
    assert md.startswith("**Right**\n\n") and "\n\n**Wrong**\n\n1. " in md and "\n\n**Incomplete**\n\n2. " in md
    assert "`arch_sub.c:396`" in md and "`sub 2 0 99 cmplt 4` → `AddressSanitizer: double-free`" in md
    alnum = lambda s: "".join(c for c in s if c.isalnum())  # noqa: E731
    assert alnum(md) == alnum(src)


def test_review_render_escapes_raw_html_and_keeps_list_numbers():
    html = rt.render("**Wrong**\n\n1. a\n\n**Incomplete**\n\n2. b <script>x</script> bin_<tree>\n3. c")
    assert "<script>" not in html and "&lt;script&gt;" in html and "&lt;tree&gt;" in html
    assert '<ol start="2">' in html and 'class="fr-l fr-wrong"' in html and "1 wrong, 2 incomplete" in html


def test_committed_fix_reviews_are_markdown_that_renders_to_the_same_words():
    import html as htmllib
    import re

    data = _committed_718()
    n = 0
    for f in data["findings"] + data["new"]:
        u = f.get("upstream_fix_review") or {}
        for k in ("details", "compared_with_ours"):
            md = u.get(k)
            if not md:
                continue
            n += 1
            shown = htmllib.unescape(re.sub(r"<[^>]+>", "", rt._converter().convert(md)))
            alnum = lambda s: "".join(c for c in s if c.isalnum())  # noqa: E731
            assert alnum(shown) == alnum(re.sub(r"(?m)^\s*\d+\. ", "", md)), (f.get("id") or f.get("local_id"), k)
    assert n > 100


def test_what_we_ran_is_markdown_that_renders_to_the_same_words_and_keeps_existing_code_spans():
    import html as htmllib
    import re

    src = "repro/run.sh TREE:\n  pristine 7.0.18 ASan: `gra01 64 0` -> 'ret=0'; hangs\n  series: ok"
    md = rt.run_to_markdown(src)
    assert "- **pristine 7.0.18 ASan:** `gra01 64 0` → `ret=0`; hangs" in md and "- **series:** ok" in md
    assert "\\`" not in md, "backticks the author already wrote are code, not text"
    data = _committed_718()
    n = 0
    for f in data["findings"] + data["new"]:
        md = f.get("ran")
        if not md:
            continue
        n += 1
        shown = htmllib.unescape(re.sub(r"<[^>]+>", "", rt._converter().convert(md)))
        alnum = lambda s: "".join(c for c in s if c.isalnum())  # noqa: E731
        assert alnum(shown) == alnum(re.sub(r"(?m)^\s*(-|\d+\.) ", "", md)), f.get("id") or f.get("local_id")
    assert n > 300
