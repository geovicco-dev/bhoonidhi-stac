"""Checks the library's sources against the web and against the copies that
were read.

    uv run python scripts/check_library_sources.py links
    uv run python scripts/check_library_sources.py quotes <copies folder>

``links`` fetches every source's address and fails when one does not load.
``quotes`` needs the folder holding the copies named in ``sources.toml``
(``copy``): it checks each copy's checksum, then finds every quote the library
cites in the text saved beside the copy (``<copy>.txt`` for a PDF, ``<copy>.md``
for a web page). Quotes are compared without spacing, case or markup, so a
table row broken across lines by the PDF's layout still matches.

Both print one line per problem and exit 1 when there is any.
"""

from __future__ import annotations

import hashlib
import html
import re
import shutil
import ssl
import subprocess
import sys
import time
import unicodedata
import urllib.error
import urllib.request
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from bhoonidhi_stac import library

USER_AGENT = "Mozilla/5.0 (bhoonidhi-stac library source check)"


def _cites(node: Any, where: str) -> Iterator[tuple[str, dict[str, Any]]]:
    if isinstance(node, dict):
        for c in node.get("cite") or []:
            yield where, c
        for key, value in node.items():
            if key != "cite":
                yield from _cites(value, where)
    elif isinstance(node, list):
        for value in node:
            yield from _cites(value, where)


def every_cite() -> Iterator[tuple[str, dict[str, Any]]]:
    """Every cite in the library, with the file it is in."""
    yield from _cites(library.spectrum(), "spectrum.toml")
    for sid, s in library.sensors().items():
        yield from _cites(s, f"sensors/{sid}.toml")
    for tid, t in library.topics().items():
        yield from _cites(t, f"topics/{tid}.toml")


def squash(text: str) -> str:
    """Text without spacing, case, markup or typographic variants."""
    s = unicodedata.normalize(
        "NFKC", html.unescape(re.sub(r"</?[a-zA-Z][^<>]*>", "", text))
    ).lower()
    s = re.sub(r"(?m)^\s*>\s?", "", s)
    # Windows-1252 punctuation read as Unicode control characters (U+0080 to
    # U+009F), as some government pages serve their apostrophes.
    s = re.sub("[\u0080-\u009f]", "", s)
    s = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", s)
    s = s.translate(
        str.maketrans(
            {
                "\u2010": "-",
                "\u2011": "-",
                "\u2012": "-",
                "\u2013": "-",
                "\u2014": "-",
                "\u2212": "-",
                "\u2018": None,
                "\u2019": None,
                "'": None,
                "\u201c": '"',
                "\u201d": '"',
                "\u00ad": None,
                "*": None,
                "_": None,
                "|": None,
                "\\": None,
                "`": None,
            }
        )
    )
    return re.sub(r"\s+", "", s)


def _fetch(url: str, context: ssl.SSLContext | None = None) -> str:
    request = urllib.request.Request(
        url, headers={"User-Agent": USER_AGENT, "Accept": "*/*"}
    )
    try:
        with urllib.request.urlopen(request, timeout=60, context=context) as response:
            return str(response.status)
    except urllib.error.HTTPError as e:
        # Cloudflare's check for scripts: a person passes it in a browser.
        if (
            e.code == 403
            and (e.headers.get("cf-mitigated") or "").lower() == "challenge"
        ):
            return "200 (behind a bot check that a browser passes)"
        return str(e.code)


def _status(url: str) -> tuple[str, str]:
    """The address's HTTP status, asked twice before it counts as failing. A
    server that sends its certificate without the intermediate one (OpenSSL
    errors 20 and 21) loads in a browser, which fetches the missing
    certificate itself; its status is read without the chain check and
    marked. An expired or wrong certificate stays a failure."""
    status = ""
    for attempt in range(2):
        try:
            status = _fetch(url)
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            cert = getattr(e, "reason", e)
            if not isinstance(cert, ssl.SSLCertVerificationError):
                status = f"unreachable ({e})"
            elif cert.verify_code not in (20, 21):
                return url, f"unreachable ({cert.verify_message})"
            else:
                try:
                    return (
                        url,
                        f"{_fetch(url, ssl._create_unverified_context())} (incomplete certificate chain)",
                    )
                except (urllib.error.URLError, TimeoutError, OSError) as inner:
                    status = f"unreachable ({inner})"
        if status.startswith(("2", "3")) or status in ("404", "410"):
            return url, status
        if attempt == 0:
            time.sleep(5)
    return url, status


def check_links() -> list[str]:
    urls = sorted({s["url"] for s in library.sources().values()})
    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(_status, urls))
    for url, status in results:
        print(f"{status}  {url}")
    return [
        f"{url}: {status}"
        for url, status in results
        if not status.startswith(("2", "3"))
    ]


def _text_of(copy: Path) -> str | None:
    """The text saved beside a copy: ``<name>.txt`` or ``<name>.md`` for a
    PDF or web page (also ``<name>.<ext>.txt``), or the copy itself when it
    is text."""
    sides = [
        copy.with_suffix(".txt"),
        copy.with_suffix(".md"),
        copy.with_name(copy.name + ".txt"),
        copy.with_name(copy.name + ".md"),
    ]
    if copy.suffix in (".txt", ".md", ".json"):
        sides.insert(0, copy)
    for side in sides:
        if side.is_file():
            return side.read_text(encoding="utf-8", errors="replace")
    return None


def _texts_of(copy: Path) -> list[str]:
    """Every reading of a copy's text a quote may be found in: the text saved
    beside it, the PDF read again in reading order and in content order (a
    two-column page laid out by ``pdftotext -layout`` mixes its columns line
    by line), and each with the hyphens that break words across lines taken
    out."""
    texts = []
    if (saved := _text_of(copy)) is not None:
        texts.append(saved)
    if copy.suffix == ".pdf" and shutil.which("pdftotext"):
        for mode in ([], ["-raw"]):
            run = subprocess.run(
                ["pdftotext", *mode, str(copy), "-"],
                capture_output=True,
                text=True,
                check=False,
            )
            if run.returncode == 0:
                texts.append(run.stdout)
    return texts + [re.sub(r"(\w)-[ \t]*\n\s*(\w)", r"\1\2", t) for t in texts]


def check_quotes(folder: Path) -> list[str]:
    problems: list[str] = []
    texts: dict[str, list[str] | None] = {}
    for sid, s in library.sources().items():
        copy = folder / s.get("copy", "")
        if not s.get("copy") or not copy.is_file():
            problems.append(f"{sid}: no copy at {copy}")
            texts[sid] = None
            continue
        digest = hashlib.sha256(copy.read_bytes()).hexdigest()
        if digest != s["sha256"]:
            problems.append(
                f"{sid}: the copy's checksum is {digest}, sources.toml says {s['sha256']}"
            )
        readings = _texts_of(copy)
        texts[sid] = [squash(t) for t in readings] or None
        if not readings:
            problems.append(f"{sid}: no text saved beside {copy.name}")
    checked = 0
    for where, cite in every_cite():
        found = texts.get(cite["source"])
        if found is None:
            continue
        checked += 1
        quote = squash(cite["quote"])
        if not any(quote in t for t in found):
            problems.append(
                f"{where}: quote not found in {cite['source']}: {cite['quote']!r}"
            )
    print(
        f"checked {checked} quotes against {sum(1 for t in texts.values() if t)} copies"
    )
    return problems


def main() -> int:
    if len(sys.argv) >= 2 and sys.argv[1] == "links":
        problems = check_links()
    elif len(sys.argv) == 3 and sys.argv[1] == "quotes":
        problems = check_quotes(Path(sys.argv[2]))
    else:
        print(__doc__)
        return 2
    for p in problems:
        print(f"PROBLEM  {p}")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
