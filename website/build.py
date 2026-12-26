#!/usr/bin/env python3
"""Build the runthere website.

    python website/build.py --root . --out _site --strict

Documentation pages are generated from the repository's own markdown, so they cannot drift from it.
The front page is templates/home.html. Its install commands, status note, table of everyday commands
and safety rules are read from the README, and its terminal transcripts are the files in demo/,
which demo/capture.py records from the real program. llms.txt is an index of the same markdown for
language models (https://llmstxt.org/).

A missing source file or README heading is a warning, and an error with --strict. A broken link or
anchor is always an error.
"""

import argparse
import html
import posixpath
import re
import shutil
import sys
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import unquote, urlsplit

import markdown

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
from i18n.check_translations import BAR, LANGUAGES  # noqa: E402

REPO = "https://github.com/ApoorvSaxena0109/runthere"
SITE_URL = "https://apoorvsaxena0109.github.io/runthere/"
BRANCH = "main"
RAW = "https://raw.githubusercontent.com/ApoorvSaxena0109/runthere/%s/" % BRANCH
MARKER = ".nojekyll"  # tells Pages to serve files as they are; also marks a folder we may replace
SHELL = ("bash", "sh", "shell", "powershell")
IMAGES = (".svg", ".png", ".jpg", ".jpeg", ".gif", ".webp")

# Pages made from whole files: page -> (source, title, description).
# Any other docs/*.md gets a page of its own without being listed here.
FILE_PAGES = {
    "getting-started.html": ("docs/getting-started.md", "Getting started",
                             "Installing, pairing, results, long jobs, Docker, tunnels and uninstalling."),
    "troubleshooting.html": ("docs/troubleshooting.md", "Troubleshooting",
                             "Error messages and what to do about them."),
    "agents.html": ("docs/agents.md", "AI coding agents",
                    "Set up a coding agent and limit what it can do."),
    "reference.html": ("docs/reference.md", "Command reference",
                       "Every command, option, exit code and environment variable."),
    "security.html": ("docs/security.md", "Security model",
                      "What is protected, what is not, and what is stored where."),
    "security-policy.html": ("SECURITY.md", "Security policy",
                             "How to report a vulnerability."),
    "contributing.html": ("CONTRIBUTING.md", "Contributing", "How to work on runthere."),
    "code-of-conduct.html": ("CODE_OF_CONDUCT.md", "Code of conduct",
                             "What is expected of everyone who takes part."),
    "changelog.html": ("CHANGELOG.md", "Changelog", "What changed in each release."),
}

# Pages made from README sections: page -> (title, description, [heading patterns]).
README_PAGES = {
    "quick-start.html": ("Install and quick start", "Install runthere, pair two machines, run a job.",
                         [r"^install", r"^quick ?start", r"^everyday use"]),
}

# Menu groups, in reading order. Pages from extra docs/*.md files join "Reference".
GROUPS = [
    ("Start here", ["quick-start.html", "getting-started.html", "agents.html",
                    "troubleshooting.html"]),
    ("Reference", ["reference.html", "security.html"]),
    ("Project", ["contributing.html", "code-of-conduct.html", "security-policy.html",
                 "changelog.html"]),
]
TOP_NAV = [("quick-start.html", "Quick start"), ("docs.html", "Docs"), ("agents.html", "Agents"),
           ("security.html", "Security")]


class Problems:
    def __init__(self):
        self.warnings, self.errors = [], []

    def warn(self, message):
        if message not in self.warnings:
            self.warnings.append(message)

    def error(self, message):
        if message not in self.errors:
            self.errors.append(message)


# ---- markdown -------------------------------------------------------------------------------

FENCE = re.compile(r"^([ \t]*)(`{3,}|~{3,})[ \t]*([\w+.-]*)[^`]*$")
LIST_ITEM = re.compile(r"(?:[-*+]|\d{1,9}[.)])[ \t]+")


def extract_fences(text):
    """Swap fenced code for placeholders. Python-Markdown cannot handle fences inside lists."""
    out, blocks = [], []
    lines = text.split("\n")
    i = 0
    while i < len(lines):
        opening = FENCE.match(lines[i])
        if not opening:
            out.append(lines[i])
            i += 1
            continue
        indent, fence, lang = opening.groups()
        closing = re.compile(r"^[ \t]*%s{%d,}[ \t]*$" % (fence[0], len(fence)))
        body = []
        i += 1
        while i < len(lines) and not closing.match(lines[i]):
            line = lines[i]
            body.append(line[len(indent):] if line.startswith(indent) else line.lstrip())
            i += 1
        i += 1
        blocks.append((lang.lower(), "\n".join(body)))
        out += ["", "%sRTBLOCK%dX" % (indent, len(blocks) - 1), ""]
    return "\n".join(out), blocks


def widen_lists(text):
    """Python-Markdown wants list content indented by 4 spaces; GitHub also accepts 2."""
    out, columns = [], []  # content column of each open list item
    for line in text.split("\n"):
        body = line.lstrip(" ")
        if not body:
            out.append("")
            continue
        indent = len(line) - len(body)
        while columns and indent < columns[-1]:
            columns.pop()
        item = LIST_ITEM.match(body)
        if columns or (item and indent < 4):
            out.append("    " * len(columns) + body)
        else:
            out.append(line)
        if item and (columns or indent < 4):
            columns.append(indent + item.end())
    return "\n".join(out)


def slug(text):
    """The anchor GitHub gives a heading."""
    return re.sub(r"[^\w\- ]", "", text.strip().lower()).replace(" ", "-")


def code_block(lang, code):
    copy = ""
    body = html.escape(code, quote=False)
    if lang == "prompt":
        copy = ' data-copy="prompt"'
    elif lang in SHELL:
        copy = " data-copy"
        body = re.sub(r"(?m)(^|[ \t]{2,})(#.*)$", r'\1<span class="c">\2</span>', body)
    return '<div class="%s"%s><pre tabindex="0"><code>%s</code></pre></div>' % (
        "code" if lang else "code output", copy, body)


def label_cells(table):
    """Give each cell its column name, which the phone layout shows beside the value."""
    names = [html.escape(html.unescape(re.sub(r"<[^>]+>", "", cell)))
             for cell in re.findall(r"<th\b[^>]*>(.*?)</th>", table, re.S)]

    def row(match):
        column = iter(names)
        return re.sub(r"<td\b", lambda m: '<td data-label="%s"' % next(column, ""), match[0])

    return re.sub(r"<tr>.*?</tr>", row, table, flags=re.S)


def render(text):
    """Markdown to HTML. Returns (html, [(level, anchor, label)])."""
    text, blocks = extract_fences(text)
    # GitHub reads markdown inside <details>; Python-Markdown needs to be told.
    text = re.sub(r"(?m)^<details(?![^>]*markdown=)", '<details markdown="1"', text)
    body = markdown.markdown(widen_lists(text), extensions=["tables", "sane_lists", "md_in_html"],
                             output_format="html")
    body = re.sub(r"</?picture\b[^>]*>|<source\b[^>]*>", "", body)
    body = re.sub(r"<blockquote>\s*<p>\[!(NOTE|TIP|IMPORTANT|WARNING|CAUTION)\]\s*",
                  lambda m: '<blockquote class="callout"><p><strong class="callout-title">%s</strong> '
                  % m[1].title(), body)
    body = re.sub(r"<p>RTBLOCK(\d+)X</p>|RTBLOCK(\d+)X",
                  lambda m: code_block(*blocks[int(m[1] or m[2])]), body)
    headings, seen = [], {}

    def add_anchor(match):
        level, inner = int(match[1]), match[2]
        label = html.unescape(re.sub(r"<[^>]+>", "", inner))
        base = slug(label)
        count = seen.get(base, 0)
        seen[base] = count + 1
        anchor = "%s-%d" % (base, count) if count else base
        headings.append((level, anchor, label))
        link = ('<a class="anchor" href="#%s" aria-label="Link to this section">#</a>' % anchor
                if level > 1 else "")
        return '<h%d id="%s">%s%s</h%d>' % (level, anchor, inner, link, level)

    body = re.sub(r"<h([1-6])>(.*?)</h\1>", add_anchor, body, flags=re.S)
    body = re.sub(r"<table>.*?</table>", lambda m: label_cells(m[0]), body, flags=re.S)
    body = body.replace("<table>", '<div class="table-wrap" tabindex="0"><table>')
    body = body.replace("</table>", "</table></div>")
    return body, headings


def split_sections(text):
    """The level-2 sections of a document as [(title, markdown)], ignoring headings in code."""
    sections, fence = [], None
    for line in text.split("\n"):
        opening = FENCE.match(line)
        if fence:
            if line.strip().startswith(fence):
                fence = None
        elif opening:
            fence = opening[2]
        elif line.startswith("## "):
            sections.append((line[3:].strip(), []))
        if sections:
            sections[-1][1].append(line)
    return [(title, "\n".join(lines).rstrip() + "\n") for title, lines in sections]


def find_section(sections, pattern):
    for title, text in sections:
        if re.search(pattern, title, re.I):
            return title, text
    return None


# ---- pages ----------------------------------------------------------------------------------

def read(path):
    return path.read_text(encoding="utf-8").replace("\r\n", "\n")


def readme_page(title, description, chosen):
    body, headings = render("# %s\n\n%s" % (title, "\n".join(text for _, text in chosen)))
    return dict(source="README.md", title=title, description=description, body=body, headings=headings)


def front_page_parts(root, problems):
    """What the front page takes from the documents, so that it is written in one place only."""
    parts = {}
    wanted = {
        "everyday": ("README.md", r"^everyday use"),
        "safety": ("README.md", r"^safety"),
        "plain_ssh": ("docs/getting-started.md", r"why not just ssh"),
    }
    for name, (source, pattern) in wanted.items():
        path = root / source
        found = find_section(split_sections(read(path)), pattern) if path.is_file() else None
        if not found:
            problems.warn("%s: no heading matching /%s/ for the front page" % (source, pattern))
        body = render(found[1].split("\n", 1)[1])[0] if found else ""
        parts[name] = dict(source=source, body=body)
    readme = root / "README.md"
    status = re.search(r"(?m)^> \*\*Status:\*\* (.+)$", read(readme)) if readme.is_file() else None
    # No note is not a problem: the README drops it when there is nothing left to warn about.
    body = '<p class="status"><strong>Status:</strong> %s</p>' % render(status[1])[0][3:-4] if status else ""
    parts["status"] = dict(source="README.md", body=body)
    return parts


def collect_pages(root, problems):
    """Render every documentation page that has its sources, in menu order."""
    pages = {}
    readme = root / "README.md"
    sections = split_sections(read(readme)) if readme.is_file() else []
    if not sections:
        problems.warn("README.md is missing or has no '## ' sections")

    for name, (title, description, patterns) in README_PAGES.items():
        chosen = []
        for pattern in patterns:
            found = find_section(sections, pattern)
            if found:
                chosen.append(found)
            else:
                problems.warn("README.md: no heading matching /%s/ for %s" % (pattern, name))
        pages[name] = readme_page(title, description, chosen)

    files = dict(FILE_PAGES)
    listed = {source for source, _, _ in files.values()}
    extra = []
    for path in sorted((root / "docs").glob("*.md")):
        source = "docs/" + path.name
        if source in listed:
            continue
        name = slug(path.stem) + ".html"
        if name in README_PAGES or name in files or name in ("index.html", "docs.html", "404.html"):
            name = "doc-" + name
        heading = re.search(r"(?m)^# (.+)$", read(path))
        title = heading[1].strip() if heading else path.stem.replace("-", " ").capitalize()
        files[name] = (source, title, "%s: runthere documentation." % title)
        extra.append(name)

    for name, (source, title, description) in files.items():
        if not (root / source).is_file():
            problems.warn("missing source: %s (page %s not built)" % (source, name))
            continue
        text = read(root / source)
        if not re.search(r"(?m)^# ", text):
            text = "# %s\n\n%s" % (title, text)
        # "## Contents" is for GitHub; here the headings are listed beside the text.
        contents_list = find_section(split_sections(text), r"^contents$")
        if contents_list:
            text = text.replace(contents_list[1].rstrip("\n"), "", 1)
        body, headings = render(text)
        pages[name] = dict(source=source, title=title, description=description,
                           body=body, headings=headings)

    order = []
    for group, names in GROUPS:
        order += names + (extra if group == "Reference" else [])
    pages = {name: pages[name] for name in order if name in pages}
    for code, label in LANGUAGES:
        source = "i18n/README.%s.md" % code
        if not (root / source).is_file():
            continue
        # Replace the repository language bar, logo and badges with site navigation.
        text = BAR.sub("", read(root / source))
        text = re.sub(r"<picture>.*?</picture>", "", text, count=1, flags=re.S)
        text = re.sub(r"(?m)^\[!\[([^\]]+)\]\([^)]+\)\]", r"[\1]", text)
        text = re.sub(r"(?m)^\[CI\].*\n(?:^\[.*\]\(https://.*\)\n)*", "", text, count=1)
        body, headings = render(re.sub(r"(?m)^### ", "# ", text, count=1))
        if not headings or headings[0][0] != 1:
            problems.error("%s: missing translated title" % source)
            continue
        pages["readme-%s.html" % code] = dict(
            source=source, lang=code, title=label, description=headings[0][2],
            body=body, headings=headings)
    return pages


def rewrite_links(root, pages, parts, problems):
    """Point links that work on GitHub at site pages, or else at GitHub."""
    ids = {name: {anchor for _, anchor, _ in page["headings"]} for name, page in pages.items()}
    by_source = {page["source"]: name for name, page in pages.items() if page["source"] != "README.md"}
    readme_pages = [name for name, page in pages.items() if page["source"] == "README.md"]
    readme = root / "README.md"
    readme_ids = {anchor for _, anchor, _ in render(read(readme))[1]} if readme.is_file() else set()

    def resolve(url, source, current):
        # The README links to the documents on GitHub, for PyPI. Here they are pages of the site.
        prefix = "%s/blob/%s/" % (REPO, BRANCH)
        if url.startswith(prefix):
            path, mark, anchor = url[len(prefix):].partition("#")
            if path == "README.md" or path in by_source:
                url = posixpath.relpath(path, posixpath.dirname(source) or ".") + mark + anchor
        parts = urlsplit(url)
        if parts.scheme or url.startswith("//"):
            return url
        anchor = unquote(parts.fragment)
        suffix = "#" + parts.fragment if parts.fragment else ""
        target = source
        if parts.path:
            target = posixpath.normpath(posixpath.join(posixpath.dirname(source), unquote(parts.path)))
        if target == "README.md":
            if not anchor:
                return "docs.html"
            for name in [current] + readme_pages:
                if name in readme_pages and anchor in ids[name]:
                    return suffix if name == current else name + suffix
            if anchor in readme_ids:
                return "%s/blob/%s/README.md%s" % (REPO, BRANCH, suffix)
            problems.error("%s: no heading for link %s" % (source, url))
        elif target in by_source:
            name = by_source[target]
            if anchor and anchor not in ids[name]:
                problems.error("%s: no heading for link %s" % (source, url))
            return suffix if name == current and suffix else name + suffix
        else:
            path = root / target
            if target.startswith("..") or target.startswith("/") or not path.exists():
                problems.warn("%s: link to a missing file: %s" % (source, url))
            kind = "tree" if path.is_dir() else "blob"
            return "%s/%s/%s/%s%s" % (REPO, kind, BRANCH, target.lstrip("./") if target.startswith("./")
                                      else target, suffix)
        return url

    documents = list(pages.items()) + [("index.html", part) for part in parts.values()]
    for current, page in documents:
        source = page["source"]

        def link(match):
            url = resolve(html.unescape(match[2]), source, current)
            return match[1] + html.escape(url) + match[3]

        def image(match):
            tag = match[0]
            src = html.unescape(re.search(r'src="([^"]*)"', tag)[1])
            alt = re.search(r'alt="([^"]*)"', tag)
            alt = alt[1] if alt else "image"
            if not urlsplit(src).scheme:
                local = posixpath.normpath(posixpath.join(posixpath.dirname(source), unquote(src)))
                if local.startswith("docs/assets/") and (root / local).is_file() and local.endswith(IMAGES):
                    shown = "assets/" + local[len("docs/assets/"):]
                    return tag.replace('src="%s"' % html.escape(src), 'src="%s"' % html.escape(shown))
            # The site makes no third-party requests, so remote images become links.
            url = src if urlsplit(src).scheme else resolve(src, source, current)
            return '<a href="%s">%s</a>' % (html.escape(url), alt)

        page["body"] = re.sub(r"<img\b[^>]*>", image, page["body"])
        page["body"] = re.sub(r'(<a\b[^>]*?href=")([^"]*)(")', link, page["body"])


def fill(template, values, where):
    def value(match):
        if match[1] not in values:
            raise SystemExit("error: %s: unknown placeholder {{%s}}" % (where, match[1]))
        return values[match[1]]

    return re.sub(r"\{\{([\w.-]+)\}\}", value, template)


def terminal(path):
    """A transcript file as a terminal window. Lines starting with % are notes, not output."""
    title, lines, kind = "Terminal", [], "terminal"
    for line in read(path).split("\n"):
        if line.strip() == "% columns":  # a table: scroll sideways rather than wrap
            kind = "terminal columns"
        elif line.startswith("% title:"):
            title = line.split(":", 1)[1].strip()
        elif not line.startswith("%"):
            lines.append(line)
    commands, shown = [], []
    for line in "\n".join(lines).strip("\n").split("\n"):
        if line.startswith("$ "):
            commands.append(line[2:])
            shown.append('<span class="cmd"><span class="prompt">$ </span>%s</span>'
                         % html.escape(line[2:], quote=False))
        elif line.startswith("runthere:"):
            shown.append('<span class="msg">%s</span>' % html.escape(line, quote=False))
        else:
            shown.append(html.escape(line, quote=False))
    return ('<figure class="%s" data-copy data-copy-text="%s">'
            '<figcaption>%s</figcaption><pre tabindex="0"><code>%s</code></pre></figure>'
            % (kind, html.escape("\n".join(commands)), html.escape(title), "\n".join(shown)))


def install_commands(root, problems):
    """The install lines of the README, so the landing page always shows the same ones."""
    found = {}
    readme = root / "README.md"
    sections = split_sections(read(readme)) if readme.is_file() else []
    section = find_section(sections, r"^install")
    if section:
        for lang, code in extract_fences(section[1])[1]:
            for line in code.split("\n"):
                line = line.strip()
                if line.startswith("uv tool install "):
                    found.setdefault("uv", line)
                elif line.startswith("pipx install "):
                    found.setdefault("pipx", line)
                elif line.startswith("brew install "):
                    found.setdefault("Homebrew", line)
    if not found:
        problems.warn("README.md: no 'uv tool install', 'pipx install' or 'brew install' line under Install")
    return found


def install_rows(commands):
    if not commands:
        return '<p><a href="docs.html">See the install instructions.</a></p>'
    return "".join(
        '<div class="install-row"><span class="tool">%s</span>%s</div>' % (tool, code_block("sh", command))
        for tool, command in commands.items())


def groups(pages):
    """[(group title, [page names])] for the pages that exist."""
    grouped, listed = [], {name for _, names in GROUPS for name in names}
    translations = [name for name, page in pages.items() if "lang" in page]
    listed.update(translations)
    for title, names in GROUPS + [("Translations", translations)]:
        here = [name for name in pages if name in names
                or (title == "Reference" and name not in listed)]
        if here:
            grouped.append((title, here))
    return grouped


def sidebar(pages, current):
    def item(name, title):
        mark = ' aria-current="page"' if name == current else ""
        return '<li><a href="%s"%s>%s</a></li>' % (name, mark, html.escape(title))

    out = "<ul>%s</ul>" % item("docs.html", "Overview")
    for group, names in groups(pages):
        out += '<p class="group">%s</p><ul>%s</ul>' % (
            group, "".join(item(name, pages[name]["title"]) for name in names))
    return out


def doc_cards(pages, level):
    out = ""
    for group, names in groups(pages):
        cards = "".join(
            '<li><a href="%s"><strong>%s</strong><span>%s</span></a></li>'
            % (name, html.escape(pages[name]["title"]), html.escape(pages[name]["description"]))
            for name in names)
        out += '<h%d class="group">%s</h%d><ul class="doc-cards">%s</ul>' % (level, group, level, cards)
    return out


def contents(headings):
    items = "".join(
        '<li class="level-%d"><a href="#%s">%s</a></li>' % (level, anchor, html.escape(label))
        for level, anchor, label in headings if level in (2, 3))
    if not items:
        return ""
    return ('<nav class="toc" aria-label="On this page"><details open><summary>On this page</summary>'
            "<ul>%s</ul></details></nav>" % items)


def pager(pages, current):
    names = list(pages)
    at = names.index(current)
    links = ""
    if at > 0:
        links += '<a class="previous" href="%s"><span>Previous</span>%s</a>' % (
            names[at - 1], html.escape(pages[names[at - 1]]["title"]))
    if at + 1 < len(names):
        links += '<a class="next" href="%s"><span>Next</span>%s</a>' % (
            names[at + 1], html.escape(pages[names[at + 1]]["title"]))
    return links


def heading_link(pages, pattern, fallback):
    """The first heading in any page that matches, as a link."""
    for name, doc in pages.items():
        for level, anchor, label in doc["headings"]:
            if re.search(pattern, label, re.I):
                return name if level == 1 else "%s#%s" % (name, anchor)
    return fallback


def llms_text(root, pages, problems):
    """llms.txt: what runthere is, in the README's words, and where the markdown of each page is."""
    readme = root / "README.md"
    text = read(readme) if readme.is_file() else ""
    opening = re.sub(r"<!--.*?-->.*?<!--.*?-->|<picture>.*?</picture>", "", text.split("\n## ")[0],
                     flags=re.S)
    summary = next((" ".join(block.split()) for block in re.split(r"\n\s*\n", opening)
                    if block.strip()[:1].isalpha()), "")
    if not summary:
        problems.warn("README.md: no opening paragraph for llms.txt")
    out = ["# runthere", "", "> " + summary]
    status = re.search(r"(?m)^> \*\*Status:\*\* (.+)$", text)
    if status:
        out += ["", "Status: " + status[1]]
    for group, names in groups(pages):
        out += ["", "## " + ("Optional" if group == "Project" else group), ""]
        for name in names:
            page = pages[name]
            title, description = page["title"], page["description"]
            if page["source"] == "README.md":
                title, description = "README", "What runthere is, install, quick start and safety."
            out.append("- [%s](%s%s): %s" % (title, RAW, page["source"], description))
    return "\n".join(out) + "\n"


def write_site(root, out, site_url, documents, parts, problems):
    templates = {path.stem: read(path) for path in (HERE / "templates").glob("*.html")}
    base_path = urlsplit(site_url).path or "/"
    pages = {name: doc for name, doc in documents.items() if "lang" not in doc}
    languages = {"index.html": ("en", "English")}
    languages.update({name: (doc["lang"], doc["title"]) for name, doc in documents.items()
                      if "lang" in doc})

    def language_links(current):
        if len(languages) == 1:
            return ""
        links = ['<a href="%s" lang="%s" hreflang="%s"%s>%s</a>' %
                 (name, code, code, ' aria-current="page"' if name == current else "", label)
                 for name, (code, label) in languages.items()]
        return '<nav class="languages" lang="en" aria-label="Languages">%s</nav>' % " ".join(links)

    alternates = "".join(
        '<link rel="alternate" hreflang="%s" href="%s">\n' %
        (code, html.escape(site_url + ("" if name == "index.html" else name)))
        for name, (code, _) in languages.items()) if len(languages) > 1 else ""
    footer_links = "".join(
        '<li><a href="%s">%s</a></li>' % (name, html.escape(pages[name]["title"])) for name in pages)

    def nav(current):
        links, named = "", [name for name, _ in TOP_NAV]
        for name, label in TOP_NAV:
            if name != "docs.html" and name not in pages:
                continue
            mark = ""
            if name == current:
                mark = ' aria-current="page"'
            elif name == "docs.html" and current in pages and current not in named:
                mark = ' aria-current="true"'
            links += '<a href="%s"%s>%s</a>' % (name, mark, label)
        return links

    def page(name, title, description, content, body_class):
        is_404 = name == "404.html"
        values = {
            "lang": documents.get(name, {}).get("lang", "en"),
            "alternates": alternates if name in languages else "",
            "title": html.escape(title),
            "description": html.escape(description),
            "page_url": site_url + ("" if name == "index.html" else name),
            "site_url": site_url,
            # A missing page can be requested at any depth, so 404.html needs a fixed base.
            "base_tag": '<base href="%s">' % base_path if is_404 else "",
            "skip_url": "404.html#main" if is_404 else "#main",
            "body_class": body_class,
            "content": content,
            "nav": nav(name),
            "footer_links": footer_links,
        }
        (out / name).write_text(fill(templates["base"], values, "base.html"), encoding="utf-8")

    def link(name):
        return name if name in pages else "docs.html"

    home = {
        "languages": language_links("index.html"),
        "install": install_rows(install_commands(root, problems)),
        "quick_link": link("quick-start.html"),
        "agents_link": link("agents.html"),
        "security_link": link("security.html"),
        "several_link": heading_link(pages, r"^several machines", link("getting-started.html")),
        "tunnel_link": heading_link(pages, r"cannot reach|tunnel", link("getting-started.html")),
        "doc_cards": doc_cards(pages, 3),
        **{name: part["body"] for name, part in parts.items()},
    }
    for path in sorted((HERE / "demo").glob("*.txt")):
        home["demo-" + path.stem] = terminal(path)

    page("index.html", "runthere: give your coding agent a second computer",
         "Pair two machines once with an IP address and a one-time code, then run commands on the idle "
         "one from your terminal or an AI coding agent.",
         fill(templates["home"], home, "home.html"), "home")

    page("docs.html", "Documentation · runthere", "All runthere documentation pages.",
         fill(templates["docs"], {"doc_cards": doc_cards(pages, 2)}, "docs.html"), "docs-index")

    for name, doc in pages.items():
        content = fill(templates["doc"], {
            "sidebar": sidebar(pages, name),
            "contents": contents(doc["headings"]),
            "article": doc["body"],
            "edit_url": "%s/edit/%s/%s" % (REPO, BRANCH, doc["source"]),
            "source": doc["source"],
            "pager": pager(pages, name),
        }, "doc.html")
        page(name, doc["title"] + " · runthere", doc["description"], content, "docs-page")

    for name, doc in documents.items():
        if "lang" in doc:
            content = '<article class="wrap prose">%s%s</article>' % (language_links(name), doc["body"])
            page(name, doc["title"] + " · runthere", doc["description"], content, "docs-page")

    page("404.html", "Page not found · runthere", "This page does not exist.",
         fill(templates["404"], {"quick_link": link("quick-start.html")}, "404.html"), "missing")

    urls = "".join("<url><loc>%s%s</loc></url>" % (html.escape(site_url), "" if n == "index.html" else n)
                   for n in ["index.html", "docs.html", *documents])
    (out / "sitemap.xml").write_text('<?xml version="1.0" encoding="UTF-8"?>\n'
                                     '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
                                     "%s</urlset>\n" % urls, encoding="utf-8")
    (out / "llms.txt").write_text(llms_text(root, documents, problems), encoding="utf-8")


def copy_assets(root, out, problems):
    shutil.copytree(HERE / "static", out / "assets")
    assets = root / "docs" / "assets"
    for name in ("icon.svg", "logo-light.svg", "logo-dark.svg"):
        if not (assets / name).is_file():
            problems.warn("missing source: docs/assets/%s" % name)
    for source in sorted(assets.rglob("*")):
        target = out / "assets" / source.relative_to(assets)
        if source.is_file() and source.suffix in IMAGES and not target.exists():
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, target)
    (out / MARKER).write_text("")


# ---- checks on the finished site -------------------------------------------------------------

class References(HTMLParser):
    def __init__(self, text):
        super().__init__()
        self.ids, self.links = [], []
        self.feed(text)

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if attrs.get("id"):
            self.ids.append(attrs["id"])
        if tag == "base":
            return
        for attr in ("href", "src", "srcset"):
            if attrs.get(attr):
                self.links.append((tag, attrs.get("rel", ""), attrs[attr]))


def check_site(out, problems, site_url):
    parsed = {path.name: References(read(path)) for path in out.glob("*.html")}
    for name, page in sorted(parsed.items()):
        for duplicate in {i for i in page.ids if page.ids.count(i) > 1}:
            problems.error("%s: duplicate id %s" % (name, duplicate))
        for tag, rel, url in page.links:
            if tag == "link" and rel == "alternate" and url.startswith(site_url):
                url = url[len(site_url):] or "index.html"
            parts = urlsplit(url)
            if parts.scheme or url.startswith("//"):
                if tag != "a" and rel != "canonical" and parts.scheme != "data":
                    problems.error("%s: <%s> loads from another site: %s" % (name, tag, url))
                continue
            if parts.path.startswith("/"):
                problems.error("%s: link must be relative: %s" % (name, url))
                continue
            target = unquote(parts.path) or name
            if not (out / target).is_file():
                problems.error("%s: broken link: %s" % (name, url))
            elif parts.fragment and target in parsed and unquote(parts.fragment) not in parsed[target].ids:
                problems.error("%s: broken anchor: %s" % (name, url))

    for path in sorted(out.rglob("*")):
        if path.suffix not in (".html", ".css", ".js", ".svg", ".txt"):
            continue
        text, name = read(path), path.relative_to(out)
        if path.suffix == ".css" and re.search(r"@import|url\(\s*['\"]?(https?:)?//", text):
            problems.error("%s: stylesheet loads from another site" % name)
        if re.search("[\U0001F000-\U0001FAFF\u2600-\u27bf\ufe0f]", text):
            problems.warn("%s: contains an emoji or pictograph" % name)
        if re.search(r"/(home|Users)/[a-z_][\w.-]*/", text):
            problems.warn("%s: contains a local file path" % name)
        if re.search(r"[\w.+-]+@[\w-]+(\.[\w-]+)*\.[a-z]{2,}\b", text):
            problems.warn("%s: contains an email address" % name)


def main(argv=None):
    parser = argparse.ArgumentParser(description="Build the runthere website.")
    parser.add_argument("--root", type=Path, default=HERE.parent, help="repository root")
    parser.add_argument("--out", type=Path, help="output folder (default: ROOT/_site)")
    parser.add_argument("--strict", action="store_true", help="treat warnings as errors")
    parser.add_argument("--site-url", default="", help="public address (default: %s)" % SITE_URL)
    args = parser.parse_args(argv)

    root = args.root.resolve()
    out = (args.out or root / "_site").resolve()
    site_url = (args.site_url or SITE_URL).rstrip("/") + "/"

    if out == root or out in root.parents or out == HERE or out in HERE.parents:
        parser.error("--out must not contain the sources")
    if out.exists() and any(out.iterdir()) and not (out / MARKER).is_file():
        parser.error("%s is not empty and was not built by this script" % out)
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)

    problems = Problems()
    pages = collect_pages(root, problems)
    parts = front_page_parts(root, problems)
    rewrite_links(root, pages, parts, problems)
    copy_assets(root, out, problems)
    write_site(root, out, site_url, pages, parts, problems)
    check_site(out, problems, site_url)

    for message in problems.warnings:
        print("warning: " + message, file=sys.stderr)
    for message in problems.errors:
        print("error: " + message, file=sys.stderr)
    failed = bool(problems.errors or (args.strict and problems.warnings))
    print("%s: %d pages, %d warnings, %d errors" % (
        "failed" if failed else "built", len(list(out.glob("*.html"))),
        len(problems.warnings), len(problems.errors)))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
