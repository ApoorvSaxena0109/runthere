#!/usr/bin/env python3
"""Check the translations of README.md in this folder. English is authoritative.

    python i18n/check_translations.py             list problems; errors fail
    python i18n/check_translations.py --strict    warnings fail too
    python i18n/check_translations.py --header    the first line of a translation made now
    python i18n/check_translations.py --fix-bars  rewrite the language bars

A translation starts with a line that records which English text it was made from, then its
language bar. While that text is still the current one, the translation must have the same code
blocks, inline code, link targets and heading levels as the English. When the English has changed
since, the translation is reported as behind (a warning), and it is an error only if it still shows
code or a link that the English no longer has.
"""

import argparse
import difflib
import hashlib
import os
import re
import subprocess
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MAIN = "https://github.com/ApoorvSaxena0109/runthere/blob/main/"
LANGUAGES = (("zh-TW", "繁體中文"), ("zh-CN", "简体中文"), ("ja", "日本語"), ("es", "Español"), ("ko", "한국어"),
             ("pt-BR", "Português (Brasil)"))
BAR_START, BAR_END = "<!-- i18n-languages:start -->", "<!-- i18n-languages:end -->"
BAR = re.compile(re.escape(BAR_START) + r".*?" + re.escape(BAR_END) + r"\n?", re.S)
HEADER = re.compile(r"<!-- i18n-source: README\.md (?:sha256:([0-9a-f]{16})|(pending)) -->")
FENCE = re.compile(r"^([ \t]*)(`{3,}(?=[^`]*$)|~{3,})(.*)$")
KINDS = (("blocks", "code block"), ("spans", "inline code"), ("links", "link target"))


def read(path):
    return path.read_text(encoding="utf-8").replace("\r\n", "\n")


def bar(current=None):
    """The language bar of README.md (current=None) or of the translation into `current`."""
    entries = [(None, "English", MAIN + "README.md")]
    entries += [(code, name, "%si18n/README.%s.md" % (MAIN, code)) for code, name in LANGUAGES]
    row = " · ".join(name if code == current else "[%s](%s)" % (name, url)
                     for code, name, url in entries)
    return "%s\n%s\n%s\n" % (BAR_START, row, BAR_END)


def source_hash(readme):
    """Which English text this is. The language bar does not count, so a new language changes nothing."""
    text = BAR.sub("", readme, count=1).lstrip("\n")
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def source_at(root, wanted):
    """The first README in local Git history with this translation's source hash."""
    try:
        commits = subprocess.run(
            ["git", "log", "--all", "--format=%H", "--", "README.md"], cwd=root,
            check=True, capture_output=True, text=True, encoding="utf-8",
        ).stdout.splitlines()
    except (OSError, subprocess.CalledProcessError):
        return None
    for commit in commits:
        try:
            shown = subprocess.run(
                ["git", "show", "%s:README.md" % commit], cwd=root,
                check=True, capture_output=True, text=True, encoding="utf-8",
            ).stdout.replace("\r\n", "\n")
        except (OSError, subprocess.CalledProcessError):
            continue
        if source_hash(shown) == wanted:
            return commit, shown
    return None


def source_diff(root, language):
    """What the English README has changed since one translation was made."""
    name = "i18n/README.%s.md" % language
    path = root / name
    if not path.is_file():
        return 1, "%s: translation file is missing" % name
    first = read(path).partition("\n")[0]
    made_from = HEADER.fullmatch(first)
    if not made_from or made_from[2]:
        return 1, "%s: no source version is recorded in its first line" % name
    current = read(root / "README.md")
    if made_from[1] == source_hash(current):
        return 0, "%s: translation is current" % name
    found = source_at(root, made_from[1])
    if not found:
        return 1, ("%s: source sha256:%s is not in local Git history; "
                   "the clone may be shallow. Fetch the README history and retry."
                   % (name, made_from[1]))
    commit, old = found
    difference = difflib.unified_diff(
        BAR.sub("", old, count=1).lstrip("\n").splitlines(keepends=True),
        BAR.sub("", current, count=1).lstrip("\n").splitlines(keepends=True),
        fromfile="README.md at %s" % commit[:12], tofile="README.md (current)",
    )
    return 0, "".join(difference)


def header(readme):
    return "<!-- i18n-source: README.md sha256:%s -->" % source_hash(readme)


def slug(heading):
    """The anchor GitHub gives a heading."""
    text = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", heading.strip())
    return re.sub(r"[^\w\- ]", "", text.lower()).replace(" ", "-")


def parse(text):
    """What a translation has to keep: code, link targets and the shape of the headings."""
    blocks, prose, fence = [], [], None
    for line in BAR.sub("", text, count=1).split("\n"):
        if fence:
            indent, mark, lines = fence
            if re.match(r"[ \t]*%s{%d,}[ \t]*$" % (mark[0], len(mark)), line):
                fence = None
            else:
                lines.append(line[len(indent):] if line.startswith(indent) else line.lstrip())
            continue
        opening = FENCE.match(line)
        if opening:
            fence = (opening[1], opening[2], [opening[3].strip()])
            blocks.append(fence[2])
            prose.append("")
        else:
            prose.append(line)
    prose = re.sub(r"<!--.*?-->", "", "\n".join(prose), flags=re.S)

    levels, anchors, seen = [], {}, Counter()
    for found in re.finditer(r"(?m)^ {0,3}(#{1,6})[ \t]+(.*)$", prose):
        base = slug(found[2])
        anchors["#%s-%d" % (base, seen[base]) if seen[base] else "#" + base] = len(levels)
        seen[base] += 1
        levels.append(len(found[1]))

    spans, links = [], []

    def take(pattern, into, chunk, group=1):
        def keep(match):
            into.append(match[group])
            return " "
        return re.sub(pattern, keep, chunk)

    paragraphs = []
    for paragraph in re.split(r"\n[ \t]*\n", prose):
        paragraphs.append(take(r"(?s)(?<!`)(`+)(?!`)(.+?)(?<!`)\1(?!`)", spans, paragraph, 2))
    rest = "\n\n".join(paragraphs)
    rest = take(r"""\]\(\s*<?([^)\s>]+)>?(?:\s+(?:"[^"]*"|'[^']*'))?\s*\)""", links, rest)
    rest = take(r"(?m)^ {0,3}\[[^\]\n]+\]:[ \t]*<?([^\s>]+)>?", links, rest)
    rest = take(r"""\b(?:src|srcset|href)\s*=\s*["']([^"']*)["']""", links, rest)
    # What is left can still hold addresses that GitHub turns into links by itself.
    for url in re.findall(r"https?://[A-Za-z0-9\-._~:/?#@!$&'*+,;=%()]+", rest):
        links.append(url.rstrip(".,;:!?)'"))

    return {
        "blocks": ["\n".join(lines) for lines in blocks],
        "spans": [" ".join(span.split()) for span in spans],
        "links": [link for link in links if not link.startswith("#")],
        "anchors": [link for link in links if link.startswith("#")],
        "levels": levels,
        "ids": anchors,
    }


def shown(items):
    """A few differing items, short enough for one line of a report."""
    out = []
    for item in items[:3]:
        item = item.replace("\n", "\\n")
        out.append(repr(item if len(item) <= 80 else item[:77] + "..."))
    return ", ".join(out) + (" and %d more" % (len(items) - 3) if len(items) > 3 else "")


def compare(english, translated, current):
    """Errors in one translation. `current` says it was made from the English text as it is now."""
    errors = []
    unknown = [link for link in translated["anchors"] if link not in translated["ids"]]
    if unknown:
        errors.append("no heading for link: %s" % shown(unknown))
    for key, what in KINDS:
        ours, theirs = Counter(translated[key]), Counter(english[key])
        if not current:
            gone = [item for item in ours if item not in theirs]
            if gone:
                errors.append("%s that the English no longer has: %s" % (what, shown(gone)))
            continue
        missing, extra = list((theirs - ours).elements()), list((ours - theirs).elements())
        if missing:
            errors.append("%s missing or changed: %s" % (what, shown(missing)))
        if extra:
            errors.append("%s not in the English: %s" % (what, shown(extra)))
        if key == "blocks" and not missing and not extra and translated[key] != english[key]:
            errors.append("the code blocks are in another order than in the English")
    if current:
        if translated["levels"] != english["levels"]:
            errors.append("the headings differ: the English has levels %s, this file %s"
                          % (english["levels"], translated["levels"]))
        elif not unknown:
            # Headings are translated, so compare which heading each link leads to.
            there = Counter(english["ids"].get(link) for link in english["anchors"])
            here = Counter(translated["ids"][link] for link in translated["anchors"])
            if there != here:
                errors.append("links within the page lead to other headings than in the English")
    return errors


def check(root=ROOT):
    """(errors, warnings), each a list of (file, message)."""
    errors, warnings = [], []
    readme = read(root / "README.md")
    if not readme.startswith(bar()):
        errors.append(("README.md", "the language bar at the top is not the expected one (--fix-bars)"))
    english = parse(readme)
    expected = {"README.%s.md" % code: code for code, _ in LANGUAGES}

    for path in sorted((root / "i18n").glob("*.md")):
        if path.name not in expected:
            errors.append(("i18n/" + path.name, "not a known language; add it to LANGUAGES"))

    for filename, code in expected.items():
        name, path = "i18n/" + filename, root / "i18n" / filename
        if not path.is_file():
            errors.append((name, "missing, but the language bar links to it"))
            continue
        text = read(path)
        first, _, body = text.partition("\n")
        made_from = HEADER.fullmatch(first)
        if not made_from:
            errors.append((name, "the first line must be: %s" % header(readme)))
            continue
        if not body.startswith(bar(code)):
            errors.append((name, "the language bar under the first line is not the expected one "
                                 "(--fix-bars)"))
        translated = parse(body)
        if made_from[2]:  # a placeholder, which must not tell anyone to do anything
            warnings.append((name, "not translated yet"))
            others = [link for link in translated["links"] if link != MAIN + "README.md"]
            if translated["blocks"] or translated["spans"] or others or translated["anchors"]:
                errors.append((name, "has code or links but is marked pending; record the source "
                                     "instead (--header)"))
            continue
        current = made_from[1] == source_hash(readme)
        if not current:
            missing = [what for key, what in KINDS
                       if Counter(english[key]) - Counter(translated[key])]
            if len(translated["levels"]) < len(english["levels"]):
                missing.append("heading")
            warnings.append((name, "made from an older README.md%s"
                             % ("; new in English: " + ", ".join(missing) if missing else "")))
        errors += [(name, message) for message in compare(english, translated, current)]
    return errors, warnings


def fix_bars(root=ROOT):
    """Put the expected language bar in README.md and every translation. Returns what changed."""
    changed = []
    targets = [(root / "README.md", None)]
    targets += [(root / "i18n" / ("README.%s.md" % code), code) for code, _ in LANGUAGES]
    for path, code in targets:
        if not path.is_file():
            continue
        text = read(path)
        if BAR.search(text):
            new = BAR.sub(lambda _: bar(code), text, count=1)
        elif code is None:
            new = bar() + "\n" + text
        else:
            first, _, body = text.partition("\n")
            new = first + "\n" + bar(code) + "\n" + body.lstrip("\n")
        if new != text:
            path.write_bytes(new.encode("utf-8"))
            changed.append(path.relative_to(root).as_posix())
    return changed


def main(argv=None):
    parser = argparse.ArgumentParser(description="Check the translations of README.md.")
    parser.add_argument("--root", type=Path, default=ROOT, help="repository root")
    parser.add_argument("--strict", action="store_true", help="treat warnings as errors")
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--header", action="store_true",
                        help="print the first line of a translation of the current README.md")
    action.add_argument("--fix-bars", action="store_true", help="rewrite the language bars")
    action.add_argument("--diff", choices=[code for code, _ in LANGUAGES],
                        metavar="LANG", help="show English changes since a translation was made")
    args = parser.parse_args(argv)

    if args.header:
        print(header(read(args.root / "README.md")))
        return 0
    if args.fix_bars:
        for name in fix_bars(args.root):
            print("rewrote " + name)
        return 0
    if args.diff:
        status, result = source_diff(args.root, args.diff)
        print(result, end="" if result.endswith("\n") else "\n")
        return status
    errors, warnings = check(args.root)
    annotate = os.environ.get("GITHUB_ACTIONS") == "true"  # shown on the pull request
    for level, found in (("warning", warnings), ("error", errors)):
        for name, message in found:
            if annotate:
                print("::%s file=%s::%s" % (level, name, message.replace("%", "%25")))
            else:
                print("%s: %s: %s" % (level, name, message))
    failed = bool(errors or (args.strict and warnings))
    print("%s: %d translations, %d warnings, %d errors" % (
        "failed" if failed else "ok", len(LANGUAGES), len(warnings), len(errors)))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
