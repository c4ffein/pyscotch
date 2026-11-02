#!/usr/bin/env python3
"""Per-upstream-commit data for the Tracker's "Upstream's fixes" view.

    gen_upstream_fixes.py --scotch-git CLONE --data upstream/reports/7.0.18 [--old v7.0.17] [--new v7.0.18]

For every commit between two Scotch releases it records: who/when/what, which review report it credits, which of
our findings it targets (with our verdict on it and why it falls short), what we proposed in the previous round
for those findings, what the current series proposes on top of it, and whether each series patch can be applied
on its own to the pristine release (and, if not, which earlier series patches it needs).

Writes DATA_DIR/upstream_fixes.json. Needs a Scotch clone with both tags (git fetch --unshallow). Patch
applicability is measured with a throw-away index (git apply --cached): nothing in the clone is modified.
"""

import argparse
import json
import os
import re
import subprocess
import tempfile
from pathlib import Path

CREDIT = re.compile(r"\[(?:[^\]]*?;\s*)?report:?\s*([^\]]+)\]")
DIFF_FILE = re.compile(r"^diff --git a/(\S+) b/(\S+)", re.M)


def git(clone, *args, index=None, check=True, inp=None):
    env = dict(os.environ)
    if index:
        env["GIT_INDEX_FILE"] = index
    r = subprocess.run(
        ["git", "-C", str(clone), *args], capture_output=True, text=True, env=env, check=check, input=inp
    )
    return r


def commits_between(clone, old, new):
    out = git(clone, "log", "--reverse", "--format=%H%x1f%an%x1f%aI%x1f%s%x1f%b%x1e", f"{old}..{new}").stdout
    rows = []
    for rec in out.split("\x1e"):
        rec = rec.strip("\n")
        if not rec:
            continue
        sha, author, date, subject, body = rec.split("\x1f", 4)
        m = CREDIT.search(subject + "\n" + body)
        files = git(clone, "show", "--name-only", "--format=", sha).stdout.split()
        rows.append(
            {
                "sha": sha,
                "short": sha[:8],
                "author": author,
                "date": date[:10],
                "subject": subject,
                "report": m.group(1).strip() if m else "",
                "files": files,
                "kind": classify(subject),
            }
        )
    return rows


def classify(subject):
    s = subject.lower()
    if s.startswith(("style fix", "comment fix", "typo fix")):
        return "style"
    if s.startswith(("generate documentation", "set revision", "update `last_resort`")):
        return "release"
    return "fix"


def patch_files_of(path):
    return sorted({m.group(2) for m in DIFF_FILE.finditer(Path(path).read_text(errors="replace"))})


class Tree:
    """A scratch index seeded from a tag, to test patches without touching any work tree."""

    def __init__(self, clone, ref, tmp):
        self.clone, self.ref = clone, ref
        self.index = os.path.join(tmp, "index")

    def reset(self):
        git(self.clone, "read-tree", self.ref, index=self.index)

    def apply(self, patch, check=False):
        args = ["apply", "--cached"] + (["--check"] if check else []) + [str(patch)]
        return git(self.clone, *args, index=self.index, check=False).returncode == 0

    def apply_all(self, patches):
        self.reset()
        return all(self.apply(p) for p in patches)


def applicability(clone, new, data_dir, series):
    """For each series patch: does it apply alone on `new`? If not, the smallest set of earlier series patches
    (touching the same files) after which it does."""
    out = {}
    with tempfile.TemporaryDirectory() as tmp:
        tree = Tree(clone, new, tmp)
        paths = [(data_dir / s["combined_file"]).resolve() for s in series]
        files = [set(patch_files_of(p)) for p in paths]
        for i, s in enumerate(series):
            key = s["combined_file"]
            tree.reset()
            if tree.apply(paths[i], check=True):
                out[key] = {"applies_alone": True, "needs": []}
                continue
            cand = [j for j in range(i) if files[j] & files[i]]
            if not tree.apply_all([paths[j] for j in cand] + [paths[i]]):
                # same-file patches are not enough (e.g. a patch needs a header added by an unrelated one)
                cand = list(range(i))
                if not tree.apply_all([paths[j] for j in cand] + [paths[i]]):
                    out[key] = {"applies_alone": False, "needs": None}
                    continue
            for j in list(reversed(cand)):  # greedy minimisation
                trial = [paths[k] for k in cand if k != j] + [paths[i]]
                if tree.apply_all(trial):
                    cand.remove(j)
            out[key] = {"applies_alone": False, "needs": [series[j]["combined_file"] for j in cand]}
    return out


def previous_round_applies(clone, new, old_dir, old_data):
    """Does each patch proposed in the previous round still apply to the pristine new release?"""
    out = {}
    with tempfile.TemporaryDirectory() as tmp:
        tree = Tree(clone, new, tmp)
        for f in old_data["findings"] + old_data["new"]:
            for rel in f.get("patch_files") or []:
                if rel not in out:
                    tree.reset()
                    out[rel] = tree.apply((old_dir / rel).resolve(), check=True)
    return out


def by_id(data):
    return {(x.get("id") or x["local_id"]): x for x in data["findings"] + data["new"]}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--scotch-git", required=True)
    ap.add_argument("--data", required=True, help="upstream/reports/<new version>")
    ap.add_argument("--old", default=None)
    ap.add_argument("--new", default=None)
    ap.add_argument(
        "--reuse-applicability",
        action="store_true",
        help="keep patch_applicability from the existing output if the series is unchanged (it is the slow part)",
    )
    a = ap.parse_args()
    data_dir = Path(a.data)
    data = json.load(open(data_dir / "findings.json"))
    new_v = data["scotch_version"]
    prev = sorted(p for p in data_dir.parent.glob("*/findings.json") if p.parent != data_dir)
    old_dir = prev[-1].parent if prev else None
    old_data = json.load(open(old_dir / "findings.json")) if old_dir else None
    old_tag, new_tag = a.old or f"v{old_dir.name}", a.new or f"v{new_v}"
    clone = a.scotch_git

    cur, old = by_id(data), by_id(old_data) if old_data else {}
    series = data["series"]
    app = None
    prev_out = data_dir / "upstream_fixes.json"
    if a.reuse_applicability and prev_out.is_file():
        old_out = json.loads(prev_out.read_text())
        if set(old_out.get("patch_applicability", {})) == {s["combined_file"] for s in series}:
            app = old_out["patch_applicability"]
    if app is None:
        app = applicability(clone, new_tag, data_dir, series)
    series_of = {s["file"]: s for s in series}
    prev_ok = previous_round_applies(clone, new_tag, old_dir, old_data) if old_dir else {}

    commits = commits_between(clone, old_tag, new_tag)
    for c in commits:
        c["targets"] = []
    idx = {c["short"][:7]: c for c in commits}
    for fid_, f in cur.items():
        u = f.get("upstream_fix_review") or {}
        if not u.get("commit"):
            continue
        c = idx.get(u["commit"][:7])
        if not c:
            continue
        mine = [p for p in (f.get("patch_files") or [])]
        theirs = [
            {"file": p, "round": old_dir.name, "applies_on_new": prev_ok.get(p)}
            for p in ((old.get(fid_) or {}).get("patch_files") or [])
        ]
        c["targets"].append(
            {
                "id": fid_,
                "title": f.get("our_title", ""),
                "status": f.get("status", ""),
                "severity": f.get("severity", ""),
                "verdict": u.get("verdict", ""),
                "why": u.get("details", ""),
                "compared_with_ours": u.get("compared_with_ours", ""),
                "previous_round_patches": theirs,
                "series_patches": [
                    {
                        "file": p,
                        "combined_file": series_of.get(p, {}).get("combined_file", ""),
                        "subject": series_of.get(p, {}).get("subject", ""),
                    }
                    for p in mine
                ],
            }
        )
    verdicts = [t["verdict"] for c in commits for t in c["targets"]]
    out = {
        "old": old_tag,
        "new": new_tag,
        "previous_round": old_dir.name if old_dir else "",
        "commits": commits,
        "patch_applicability": app,
        "previous_round_applies": prev_ok,
        "summary": {
            "commits": len(commits),
            "fix_commits": sum(1 for c in commits if c["kind"] == "fix"),
            "fix_commits_with_findings": sum(1 for c in commits if c["targets"]),
            "patches_apply_alone": sum(1 for v in app.values() if v["applies_alone"]),
            "patches_total": len(app),
            "verdicts": {v: verdicts.count(v) for v in sorted(set(verdicts))},
        },
    }
    (data_dir / "upstream_fixes.json").write_text(json.dumps(out, indent=1, ensure_ascii=False) + "\n")
    print(json.dumps(out["summary"]))


if __name__ == "__main__":
    main()
