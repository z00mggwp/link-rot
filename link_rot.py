"""link-rot: find broken links, images and #anchors in Markdown files."""

from __future__ import annotations

import argparse
import fnmatch
import json
import os
import re
import sys
import time
import unicodedata
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from difflib import get_close_matches
from pathlib import Path
from urllib.parse import unquote, urlsplit

__version__ = "0.1.0"
SKIP_DIRS = {"node_modules", "vendor", "venv", "dist", "build", "target", "__pycache__"}


@dataclass(frozen=True)
class Link:
    file: Path
    line: int
    url: str


@dataclass(frozen=True)
class Broken:
    link: Link
    why: str


# ---------- reading Markdown ----------

# [text](url "title") with one level of brackets in the text and parentheses in the url
INLINE = re.compile(r"!?\[(?:[^\[\]]|\[[^\]]*\](?:\([^)]*\))?)*\]\(\s*(<[^>]*>|(?:[^\s()]|\([^\s()]*\))+)(?:\s+(?:\"[^\"]*\"|'[^']*'))?\s*\)")
NESTED = re.compile(r"!\[[^\]]*\]\(\s*(<[^>]*>|(?:[^\s()]|\([^\s()]*\))+)")
DEFINITION = re.compile(r"^ {0,3}\[([^\]^][^\]]*)\]:\s*(<[^>]*>|\S+)")
REFERENCE = re.compile(r"\[([^\[\]]+)\]\[([^\[\]]*)\]")
HTML = re.compile(r"<(?:a|img)\b[^>]*?\b(?:href|src)\s*=\s*(?:\"([^\"]*)\"|'([^']*)')", re.IGNORECASE)
AUTO = re.compile(r"<(https?://[^>\s]+)>")
FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})")


def visible_lines(text: str) -> list[str]:
    """The lines with code blocks, inline code and comments blanked out, so examples are not checked."""
    text = re.sub(r"<!--.*?-->", lambda m: re.sub(r"[^\n]", " ", m[0]), text, flags=re.DOTALL)
    out, fence = [], ""
    for line in text.split("\n"):
        m = FENCE.match(line)
        if fence:
            if m and m[1][0] == fence[0] and len(m[1]) >= len(fence) and not line.strip().strip(fence[0]):
                fence = ""
            out.append("")
        elif m:
            fence = m[1]
            out.append("")
        else:
            out.append(re.sub(r"(?<!`)(`+)(?!`)(.+?)(?<!`)\1(?!`)", lambda c: " " * len(c[0]), line))
    return out


def links(file: Path, text: str) -> tuple[list[Link], list[Broken]]:
    """All links in the text, and [text][name] references whose name is never defined."""
    found: list[Link] = []
    undefined: list[Broken] = []
    lines = visible_lines(text)
    names = {re.sub(r"\s+", " ", m[1]).strip().lower() for line in lines if (m := DEFINITION.match(line))}
    for n, line in enumerate(lines, 1):
        if m := DEFINITION.match(line):
            found.append(Link(file, n, m[2].strip("<>")))
            continue
        urls = [m[1].strip("<>") for m in INLINE.finditer(line)]
        urls += [u for m in NESTED.finditer(line) if (u := m[1].strip("<>")) not in urls]
        urls += [m[1] if m[1] is not None else m[2] for m in HTML.finditer(line)]
        urls += [m[1] for m in AUTO.finditer(line)]
        found += [Link(file, n, u) for u in urls]
        rest = INLINE.sub(" ", line)
        for m in REFERENCE.finditer(rest):
            name = re.sub(r"\s+", " ", m[2] or m[1]).strip().lower()
            # Only the explicit [text][name] form: arrays such as a[1][2] are common in plain text.
            if m[2] and name not in names and not name.isdigit() and (m.start() == 0 or not rest[m.start() - 1].isalnum()):
                undefined.append(Broken(Link(file, n, m[0]), f'the link name "{name}" is not defined'))
    return found, undefined


def slug(heading: str) -> str:
    """The anchor GitHub makes for a heading."""
    s = re.sub(r"!?\[([^\]]*)\]\([^)]*\)", r"\1", heading)
    s = re.sub(r"<[^>]+>", "", s).replace("`", "").strip().lower()
    s = re.sub(r"(?<!\w)[*_]+|[*_]+(?!\w)", "", s)
    return "".join(c if c in "-_" or unicodedata.category(c)[0] in "LN" or unicodedata.category(c) in ("Mn", "Mc") else "-" if c == " " else "" for c in s)


def anchors(text: str) -> set[str]:
    out: set[str] = set()
    raw = text.split("\n")
    shown = visible_lines(text)
    counts: dict[str, int] = {}
    for i, line in enumerate(shown):
        for m in re.finditer(r"\b(?:id|name)\s*=\s*[\"']([^\"']+)[\"']", line):
            out.add(m[1].lower())
        title = None
        if re.match(r" {0,3}#{1,6}\s", line):
            title = re.sub(r"\s+#+\s*$", "", raw[i].strip().lstrip("#"))  # raw keeps `code` in headings
        elif i and re.match(r" {0,3}(=+|-+)\s*$", line) and shown[i - 1].strip() and not re.match(r"\s*([-*+>|#]|\d+\.)", shown[i - 1]):
            title = raw[i - 1]
        if title is not None:
            s = slug(title)
            n = counts.get(s, 0)
            counts[s] = n + 1
            out.add(f"{s}-{n}" if n else s)
    return out


# ---------- checking ----------


class Checker:
    def __init__(self, root: Path):
        self.root = root.resolve()
        self._anchors: dict[Path, set[str]] = {}

    def local(self, link: Link) -> str | None:
        """Why a link to a file or anchor is broken, or None."""
        path, _, fragment = link.url.partition("#")
        path = unquote(path.split("?", 1)[0])
        if not path:
            target = link.file
        else:
            target = self.root / path.lstrip("/") if path.startswith("/") else link.file.parent / path
        if not target.exists():
            return "file not found"
        base = self.root if path.startswith("/") else link.file.parent
        if real := _case_problem(base.resolve(), path.lstrip("/")):
            return f'the name is "{real}"; this breaks on Linux and GitHub'
        if fragment and target.is_file() and target.suffix.lower() in (".md", ".markdown"):
            key = target.resolve()
            if key not in self._anchors:
                self._anchors[key] = anchors(key.read_text("utf-8", errors="replace"))
            decoded = unquote(fragment)
            want = decoded.lower()
            known = self._anchors[key]
            if want not in known and not re.fullmatch(r"l\d+(-l\d+)?", want):
                reason = f'no heading "#{decoded}"'
                close = get_close_matches(want, sorted(known), n=1, cutoff=0.75)
                return f'{reason}; did you mean "#{close[0]}"?' if close else reason
        return None


def _case_problem(base: Path, path: str) -> str | None:
    """On Windows and macOS, notice a link whose upper/lower case is wrong."""
    here = base
    for part in path.split("/"):
        if part in ("", "."):
            continue
        if part == "..":
            here = here.parent
            continue
        try:
            names = os.listdir(here)
        except OSError:
            return None
        if part not in names:
            return next((n for n in names if n.lower() == part.lower()), None)
        here = here / part
    return None


def fetch(url: str, timeout: float) -> str | None:
    """Why a web link is broken, or None. Only clear failures count."""
    for attempt in range(2):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": f"link-rot/{__version__}", "Accept": "*/*"})
            with urllib.request.urlopen(req, timeout=timeout):
                return None
        except urllib.error.HTTPError as e:
            if e.code in (404, 410):
                return f"HTTP {e.code}"
            if e.code < 500 or attempt:
                # 401, 403, 429 and the like mean "not for robots", not "gone".
                return None if e.code < 500 else f"HTTP {e.code}"
        except (urllib.error.URLError, OSError, ValueError) as e:
            if attempt:
                return f"cannot connect: {getattr(e, 'reason', e)}"
        time.sleep(1)
    return None


def markdown_files(paths: list[Path]) -> list[Path]:
    out = []
    for p in paths:
        if p.is_file():
            out.append(p)
            continue
        for here, dirs, files in os.walk(p):
            dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS and (not d.startswith(".") or d == ".github"))
            out += [Path(here, f) for f in sorted(files) if f.lower().endswith((".md", ".markdown"))]
    return out


def check(paths: list[Path], root: Path, web: bool = False, ignore: tuple[str, ...] = (), timeout: float = 15, jobs: int = 8, get=fetch) -> tuple[int, list[Broken]]:
    checker = Checker(root)
    broken: list[Broken] = []
    remote: dict[str, list[Link]] = {}
    count = 0
    for file in markdown_files(paths):
        found, undefined = links(file, file.read_text("utf-8", errors="replace"))
        broken += undefined
        for link in found:
            if any(fnmatch.fnmatch(link.url, pat) for pat in ignore):
                continue
            count += 1
            scheme = urlsplit(link.url).scheme.lower() if re.match(r"[a-zA-Z][a-zA-Z0-9+.-]*:", link.url) else ""
            if scheme in ("http", "https"):
                if web:
                    remote.setdefault(link.url.split("#")[0], []).append(link)
            elif not scheme and not link.url.startswith("//") and (why := checker.local(link) if link.url else "empty link"):
                broken.append(Broken(link, why))
    if remote:
        with ThreadPoolExecutor(jobs) as pool:
            for url, why in zip(remote, pool.map(lambda u: get(u, timeout), remote)):
                if why:
                    broken += [Broken(link, why) for link in remote[url]]
    return count, sorted(broken, key=lambda b: (str(b.link.file), b.link.line))


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="backslashreplace")
    p = argparse.ArgumentParser(prog="link-rot", description="Find broken links, images and #anchors in Markdown files.")
    p.add_argument("paths", nargs="*", type=Path, default=[Path(".")], help="files or folders (default: this folder)")
    p.add_argument("-w", "--web", action="store_true", help="also check http and https links")
    p.add_argument("--root", type=Path, default=Path("."), help='folder that links starting with "/" refer to')
    p.add_argument("--ignore", action="append", default=[], metavar="PATTERN", help='skip matching links, e.g. "https://localhost*"')
    p.add_argument("--timeout", type=float, default=15)
    p.add_argument("--json", action="store_true", help="print one JSON report to stdout (GitHub annotations go to stderr)")
    p.add_argument("--github", action="store_true", default=os.environ.get("GITHUB_ACTIONS") == "true", help="also print GitHub annotations")
    p.add_argument("--version", action="version", version=__version__)
    args = p.parse_args(argv)
    for path in args.paths:
        if not path.exists():
            p.error(f"{path} does not exist")
    count, broken = check(args.paths, args.root, args.web, tuple(args.ignore), args.timeout)
    findings = []
    for b in broken:
        name = b.link.file.as_posix()
        if args.json:
            findings.append({"file": name, "line": b.link.line, "url": b.link.url, "reason": b.why})
        else:
            print(f"{name}:{b.link.line}: {b.link.url}  ({b.why})")
        if args.github:
            annotation = f"::error file={name},line={b.link.line}::Broken link {b.link.url} ({b.why})"
            print(annotation.replace("%", "%25"), file=sys.stderr if args.json else sys.stdout)
    if args.json:
        print(json.dumps({"checked": count, "web": args.web, "broken": findings}))
    else:
        print(f"{count} links checked, {len(broken)} broken" + ("" if args.web else " (web links not checked; add --web)"))
    return 1 if broken else 0


if __name__ == "__main__":
    sys.exit(main())
