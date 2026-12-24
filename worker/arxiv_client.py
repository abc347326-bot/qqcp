"""arXiv API crawler.

arXiv's API terms: at most one request every 3 seconds, single connection,
counted across all machines under your control.  This client enforces the
spacing in-process; the weekly workflow runs exactly one crawler job, so
there is no second process to coordinate with.
"""
from __future__ import annotations

import re
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

API = "https://export.arxiv.org/api/query"
NS = {"atom": "http://www.w3.org/2005/Atom", "arxiv": "http://arxiv.org/schemas/atom"}
GITHUB_RE = re.compile(r"https?://github\.com/([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)")
_last_request = 0.0


def _get(url: str) -> bytes:
    global _last_request
    wait = 3.1 - (time.monotonic() - _last_request)
    if wait > 0:
        time.sleep(wait)
    req = urllib.request.Request(
        url, headers={"User-Agent": "quantum-circuit-platform-prototype/0.1 (weekly crawler)"})
    last_exc = None
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=60) as resp:
                data = resp.read()
            _last_request = time.monotonic()
            return data
        except Exception as exc:  # noqa: BLE001 - retry transient timeouts
            last_exc = exc
            time.sleep(5 * (attempt + 1))
    raise last_exc


def search(query: str, max_results: int = 50) -> list[dict]:
    """One API call.  Returns paper metadata with extracted GitHub repos."""
    params = urllib.parse.urlencode({
        "search_query": query, "start": 0, "max_results": max_results,
        "sortBy": "submittedDate", "sortOrder": "descending",
    })
    root = ET.fromstring(_get(f"{API}?{params}"))
    papers = []
    for entry in root.findall("atom:entry", NS):
        def text(path: str) -> str:
            el = entry.find(path, NS)
            return " ".join(el.text.split()) if el is not None and el.text else ""
        arxiv_id = re.sub(r"v\d+$", "", text("atom:id").rsplit("/", 1)[-1])
        summary, comment = text("atom:summary"), text("arxiv:comment")
        # Code links hide in the abstract, the comment field, or nowhere in
        # the metadata at all (PDF footnote only).  We record what the
        # metadata actually gives us; the hit rate is measured, not assumed.
        repos = sorted({m.rstrip(".") for m in GITHUB_RE.findall(summary + " " + comment)})
        papers.append({
            "arxiv_id": arxiv_id,
            "title": text("atom:title"),
            "summary": summary,
            "authors": [a.findtext("atom:name", "", NS)
                        for a in entry.findall("atom:author", NS)],
            "published": text("atom:published"),
            "categories": [c.get("term") for c in entry.findall("atom:category", NS)],
            "comment": comment,
            "github_repos": [f"https://github.com/{r}" for r in repos],
            "abs_url": f"https://arxiv.org/abs/{arxiv_id}",
        })
    return papers
