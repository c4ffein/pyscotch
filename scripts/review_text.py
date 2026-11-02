"""Markdown for the free text of the audit data: the fix reviews (upstream_fix_review.details / compared_with_ours)
and "what we ran" (ran).

`to_markdown(text)` turns the plain strings the audit agents wrote ('Right: ... Wrong: (1) ... (2) ... Incomplete: (3)
...') into Markdown, once, losslessly: `words(text) == words(to_markdown(text))` (checked by the tests). New data should
be written as Markdown directly; `render(markdown)` is what the Tracker uses to show it (raw HTML is escaped).
"""

import re

import markdown

LABELS = ("Right", "Correct", "Wrong", "Incomplete", "Minor", "Cosmetic", "Note", "Unrelated")
LABEL_CLASS = {
    "Right": "right",
    "Correct": "right",
    "Wrong": "wrong",
    "Incomplete": "incomplete",
    "Minor": "minor",
    "Cosmetic": "minor",
    "Note": "minor",
    "Unrelated": "minor",
}
_MARK = re.compile(r"(^|(?<=[.;)\]'\"]) )(" + "|".join(LABELS) + r"): ")
_REF = re.compile(r"\b[\w./-]+\.(?:c|h|y|l|txt|j2|sh|py|json)(?::\d+(?:[-,]\d+)*)?\b")
_ITEM = re.compile(r"(?:^|(?<=[:;.,] )|(?<=[:;.,]))\((\d+)\) ")
_QUOTED = re.compile(r"(?<![\w])'([^']{2,}?)'(?![\w])")
_ABBREV = ("i.e.", "e.g.", "cf.", "vs.", "etc.", "approx.")


def words(text):
    """The word sequence of a text, markup and punctuation ignored: the conversion must not change it."""
    return re.findall(r"\w+", text)


def _code(s):
    return f"`` {s} ``" if "`" in s else f"`{s}`"


def _prose(seg):
    seg = seg.replace("\\", "\\\\").replace("*", "\\*").replace("`", "\\`").replace("[", "\\[").replace("]", "\\]")
    seg = re.sub(r"(?<![0-9A-Za-z])_|_(?![0-9A-Za-z])", r"\\_", seg)
    return seg.replace(" -> ", " → ")


def _inline(text):
    """Escape prose; set 'quoted' fragments and file:line references as code; keep existing `code` spans as they are."""
    out = []
    for j, chunk in enumerate(re.split(r"(`+[^`]+`+)", text)):  # odd indexes are code spans the author already marked
        if j % 2:
            out.append(chunk)
            continue
        for k, seg in enumerate(_QUOTED.split(chunk)):  # odd indexes are the quoted fragments
            if k % 2:
                out.append(_code(seg))
                continue
            pos = 0
            for m in _REF.finditer(seg):
                out.append(_prose(seg[pos : m.start()]))
                out.append(_code(m.group(0)))
                pos = m.end()
            out.append(_prose(seg[pos:]))
    return "".join(out)


def _clauses(text):
    """Split at '; ' outside parentheses and quotes."""
    out, depth, quoted, last = [], 0, False, 0
    for i, ch in enumerate(text):
        if ch == "`" or (ch == "'" and (i == 0 or not text[i - 1].isalnum() or quoted)):
            quoted = not quoted
        elif not quoted:
            depth += ch == "("
            depth -= ch == ")" and depth > 0
            if ch == ";" and depth == 0 and text[i + 1 : i + 2] == " ":
                out.append(text[last:i].strip())
                last = i + 1
    out.append(text[last:].strip())
    return [c for c in out if c]


def _items(text, expect):
    """(lead, [(number, text)], next number): '(n)' markers that continue the numbering."""
    marks = []
    for m in _ITEM.finditer(text):
        if int(m.group(1)) == expect + len(marks):
            marks.append(m)
    if not marks:
        return text, [], expect
    items = []
    for i, m in enumerate(marks):
        end = marks[i + 1].start() if i + 1 < len(marks) else len(text)
        items.append((int(m.group(1)), text[m.end() : end].strip().rstrip(";").strip()))
    return text[: marks[0].start()].strip(), items, expect + len(marks)


def _paragraphs(text, limit=500):
    """Long prose is cut at sentence ends into paragraphs of about two sentences."""
    if len(text) <= limit:
        return [text]
    sents, start = [], 0
    for m in re.finditer(r"(?<=[a-z0-9)'\]])\. (?=[A-Z('])", text):
        head = text[start : m.start() + 1]
        if head.rstrip().lower().endswith(_ABBREV) or text.count("'", start, m.start()) % 2:
            continue
        sents.append(head)
        start = m.end()
    sents.append(text[start:])
    paras, cur = [], ""
    for sn in sents:
        cur = (cur + " " + sn).strip()
        if len(cur) >= 220:
            paras.append(cur)
            cur = ""
    if cur:
        paras.append(cur)
    return paras


def _list(items):
    lines = []
    for n, t in items:
        clauses = _clauses(t)
        if len(t) > 300 and len(clauses) > 1:
            lines.append(f"{n}. {_inline(clauses[0])}")
            lines += [f"    - {_inline(c)}" for c in clauses[1:]]
        else:
            lines.append(f"{n}. {_inline(t)}")
    return "\n".join(lines)


def to_markdown(text):
    text = (text or "").strip()
    if not text:
        return ""
    cuts = [(m.start(2), m.end(), m.group(2)) for m in _MARK.finditer(text)]
    blocks = []
    if not cuts:
        blocks.append(("", text))
    else:
        if text[: cuts[0][0]].strip():
            blocks.append(("", text[: cuts[0][0]].strip()))
        for i, (_, end, label) in enumerate(cuts):
            stop = cuts[i + 1][0] if i + 1 < len(cuts) else len(text)
            blocks.append((label, text[end:stop].strip()))
    out, expect = [], 1
    for label, body in blocks:
        lead, items, expect = _items(body, expect)
        if label:
            out.append(f"**{label}**")
        out += [_inline(p) for p in _paragraphs(lead)] if lead else []
        if items:
            out.append(_list(items))
    return "\n\n".join(out)


_RUN_LABEL = re.compile(r"((?:[Pp]ristine|[Pp]atched|[Ss]eries|[Oo]riginal|[Bb]ase)[^:`']{0,30}): ")


def _bullet(clause):
    m = _RUN_LABEL.match(clause)
    if m:
        return f"- **{_prose(m.group(1))}:** {_inline(clause[m.end() :])}"
    return f"- {_inline(clause)}"


def run_to_markdown(text):
    """'What we ran': the command and setup first, then one bullet per run (an indented line, or a '; ' clause of a
    long text), with 'Pristine ...:' / 'Patched ...:' set in bold."""
    text = (text or "").strip()
    if not text:
        return ""
    if "\n" in text:
        lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
        lead, rest = lines[0], lines[1:]
        return "\n\n".join([_inline(lead), "\n".join(_bullet(c) for c in rest)] if rest else [_inline(lead)])
    clauses = _clauses(text)
    if len(clauses) >= 3 or (len(clauses) > 1 and len(text) > 300):
        return _inline(clauses[0]) + "\n\n" + "\n".join(_bullet(c) for c in clauses[1:])
    return "\n\n".join(_inline(p) for p in _paragraphs(text))


def _converter():
    md = markdown.Markdown(extensions=["sane_lists"])
    md.preprocessors.deregister("html_block")  # the texts quote things like bin_<tree>: never raw HTML
    md.inlinePatterns.deregister("html")
    return md


def tally(md_text):
    """'1 wrong, 4 incomplete': the numbered points under each label of a Markdown review."""
    counts, label, order = {}, None, []
    for line in md_text.splitlines():
        m = re.fullmatch(r"\*\*(" + "|".join(LABELS) + r")\*\*", line.strip())
        if m:
            label = m.group(1)
            if label not in counts:
                counts[label] = 0
                order.append(label)
        elif label and re.match(r"\d+\. ", line):
            counts[label] += 1
    return ", ".join(f"{counts[k] or 1} {k.lower()}" for k in order)


def render(md_text):
    """HTML for a Markdown review: label paragraphs get a colour class; a tally leads when there are several."""
    html = _converter().convert(md_text or "")
    for label, cls in LABEL_CLASS.items():
        html = html.replace(f"<p><strong>{label}</strong></p>", f'<p class="fr-l fr-{cls}">{label}</p>')
    t = tally(md_text or "")
    head = f'<p class="fr-sum">{t}</p>' if t.count(",") else ""
    return f'<div class="fr">{head}{html}</div>'
