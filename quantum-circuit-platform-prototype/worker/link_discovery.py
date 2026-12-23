"""Code-link discovery beyond arXiv metadata.

Measured problem: only ~2% of recent quant-ph papers carry a GitHub URL
in arXiv abstract/comment metadata.  Two free sources recover more:

  * arXiv HTML (arxiv.org/html/<id>): the full text incl. footnotes,
    where authors actually put "code available at ...".  Only papers
    with an HTML version (mostly 2023+ LaTeX submissions) have one;
    a 404 means no HTML, not no code.
  * OpenAlex API (free, polite pool via mailto): work locations and
    reconstructed abstract text, plus search over works whose arXiv
    version exists.  OpenAlex sometimes records a repository location
    that arXiv metadata does not.

Both are regex-scanned for github.com/owner/repo.  Reserved GitHub
paths (topics, orgs, features, ...) and trailing punctuation from
prose are filtered.  Requests are spaced politely; arXiv HTML is not
the API but hammering it would be rude and counterproductive.
"""
from __future__ import annotations

import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request

GITHUB_RE = re.compile(
    r"github\.com/([A-Za-z0-9][A-Za-z0-9_.-]*)/([A-Za-z0-9_.-]+)")
# arXiv HTML boilerplate: every HTML paper links these in its footer.
# Measured 2026-12-23: present in 19/19 HTML papers scanned.
BOILERPLATE_REPOS = {"arxiv/html_feedback", "brucemiller/latexml"}
RESERVED_OWNERS = {
    "topics", "orgs", "features", "about", "pricing", "marketplace",
    "explore", "settings", "notifications", "login", "join", "search",
    "sponsors", "collections", "events", "apps", "site", "security",
}
_last_html = 0.0


def extract_github_repos(text: str) -> list[str]:
    repos = set()
    for owner, repo in GITHUB_RE.findall(text or ""):
        repo = repo.rstrip(".,;:!?)]}\"'")
        if repo.endswith(".git"):
            repo = repo[:-4]
        if owner.lower() in RESERVED_OWNERS or not repo:
            continue
        if f"{owner}/{repo}".lower() in BOILERPLATE_REPOS:
            continue
        if repo.lower() in ("issues", "pulls", "wiki", "releases"):
            continue
        repos.add(f"https://github.com/{owner}/{repo}")
    return sorted(repos)


_CODE_CONTEXT = re.compile(
    r"code|available|repository|implementation|github|software|"
    r"we release|open[- ]source", re.I)


def extract_github_repos_scored(text: str) -> list[dict]:
    """Repos with a context score: links near 'code available at' words
    outrank mere citations of other people's repositories."""
    scores: dict[str, int] = {}
    for m in GITHUB_RE.finditer(text or ""):
        repos = extract_github_repos(m.group(0))
        if not repos:
            continue
        window = text[max(0, m.start() - 200):m.end() + 50]
        score = len(_CODE_CONTEXT.findall(window))
        repo = repos[0]
        scores[repo] = max(scores.get(repo, 0), score)
    return [{"repo": r, "context_score": sc}
            for r, sc in sorted(scores.items(), key=lambda kv: -kv[1])]


def arxiv_html_repos(arxiv_id: str, min_interval: float = 1.0) -> dict:
    """Scan the HTML full text for GitHub links."""
    global _last_html
    wait = min_interval - (time.monotonic() - _last_html)
    if wait > 0:
        time.sleep(wait)
    arxiv_id = re.sub(r"v\d+$", "", arxiv_id)
    url = f"https://arxiv.org/html/{arxiv_id}"
    req = urllib.request.Request(
        url, headers={"User-Agent":
                      "quantum-circuit-platform-prototype/0.1 (weekly crawler)"})
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            html = resp.read().decode(errors="replace")
            status = resp.status
    except urllib.error.HTTPError as exc:
        return {"source": "arxiv-html", "available": False,
                "status": exc.code, "repos": []}
    finally:
        _last_html = time.monotonic()
    scored = extract_github_repos_scored(html)
    return {"source": "arxiv-html", "available": status == 200,
            "status": status, "repos": [r["repo"] for r in scored],
            "scored_repos": scored}


_last_openalex = 0.0


def _openalex_get(path: str, params: dict) -> dict:
    # Measured 2026-12-23: ~20 rapid unauthenticated lookups drew a 429.
    # Space requests and honour Retry-After once; OPENALEX_MAILTO joins
    # the polite pool with higher limits.
    global _last_openalex
    params = dict(params)
    mailto = os.environ.get("OPENALEX_MAILTO")
    if mailto:
        params["mailto"] = mailto
    api_key = os.environ.get("OPENALEX_API_KEY")
    if api_key:
        # OpenAlex moved to a credit budget: unauthenticated requests
        # share a small daily pool per IP (measured exhausted, 429 with
        # Retry-After ~17h, on 2026-12-23).  A free API key has its own.
        params["api_key"] = api_key
    url = f"https://api.openalex.org{path}?{urllib.parse.urlencode(params)}"
    for attempt in range(3):
        wait = 0.25 - (time.monotonic() - _last_openalex)
        if wait > 0:
            time.sleep(wait)
        req = urllib.request.Request(
            url, headers={"User-Agent":
                          "quantum-circuit-platform-prototype/0.1"})
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                data = json.loads(resp.read())
            _last_openalex = time.monotonic()
            return data
        except urllib.error.HTTPError as exc:
            _last_openalex = time.monotonic()
            if exc.code != 429 or attempt == 2:
                raise
            retry_after = exc.headers.get("Retry-After")
            if retry_after and retry_after.isdigit() and int(retry_after) > 60:
                raise  # daily budget exhausted; retrying is pointless
            time.sleep(min(float(retry_after), 30) if retry_after
                       and retry_after.isdigit() else 2 * (attempt + 1))


def _abstract_from_inverted(index: dict | None) -> str:
    if not index:
        return ""
    words = {}
    for word, positions in index.items():
        for pos in positions:
            words[pos] = word
    return " ".join(words[i] for i in sorted(words))


def _work_repos(work: dict) -> list[str]:
    texts = [_abstract_from_inverted(work.get("abstract_inverted_index"))]
    for loc in work.get("locations") or []:
        texts.append(loc.get("landing_page_url") or "")
        texts.append(loc.get("pdf_url") or "")
    return extract_github_repos(" ".join(texts))


def openalex_repos_for_arxiv(arxiv_id: str) -> dict:
    """Look the paper up in OpenAlex by its arXiv DOI."""
    try:
        work = _openalex_get(
            f"/works/https://doi.org/10.48550/arXiv.{arxiv_id}",
            {"select": "id,doi,title,locations,abstract_inverted_index"})
    except urllib.error.HTTPError as exc:
        return {"source": "openalex", "available": False,
                "status": exc.code, "repos": []}
    return {"source": "openalex", "available": True,
            "openalex_id": work.get("id"), "repos": _work_repos(work)}


def openalex_search(query: str, max_results: int = 25) -> list[dict]:
    """Discover papers via OpenAlex search (arXiv versions only).

    Returns paper dicts in the same shape as arxiv_client.search, for
    works that have an arXiv DOI, with any GitHub repos OpenAlex knows.
    """
    try:
        data = _openalex_get("/works", {
        "search": query, "per-page": min(max_results, 200),
        "filter": "doi:https://doi.org/10.48550/arxiv",
        "sort": "publication_date:desc",
            "select": "id,doi,title,authorships,publication_date,locations,"
                      "abstract_inverted_index,primary_topic",
        })
    except urllib.error.HTTPError:
        return []  # rate-limited/unavailable: discovery is best-effort
    papers = []
    for work in data.get("results", []):
        doi = work.get("doi") or ""
        m = re.search(r"10\.48550/arXiv\.(.+)$", doi, re.I)
        if not m:
            continue
        arxiv_id = re.sub(r"v\d+$", "", m.group(1))
        papers.append({
            "arxiv_id": arxiv_id,
            "title": work.get("title") or "",
            "summary": _abstract_from_inverted(
                work.get("abstract_inverted_index")),
            "authors": [(a.get("author") or {}).get("display_name", "")
                        for a in work.get("authorships") or []],
            "published": work.get("publication_date") or "",
            "categories": [],
            "comment": "",
            "github_repos": _work_repos(work),
            "abs_url": f"https://arxiv.org/abs/{arxiv_id}",
            "discovered_via": "openalex",
        })
    return papers


def enrich_paper(paper: dict, use_html: bool = True,
                 use_openalex: bool = True, use_pdf: bool = False,
                 use_paperswithcode: bool = True) -> dict:
    """Merge metadata repos with HTML/OpenAlex/PwC/PDF discoveries.

    PDF is off by default (MBs per paper); enable as a fallback for
    papers where the cheaper sources found nothing.
    """
    found: dict[str, list[str]] = {}
    for repo in paper.get("github_repos", []):
        found.setdefault(repo, []).append("arxiv-metadata")
    checks = []
    if use_html:
        result = arxiv_html_repos(paper["arxiv_id"])
        checks.append({k: result[k] for k in ("source", "available")})
        for repo in result["repos"]:
            found.setdefault(repo, []).append("arxiv-html")
    if use_openalex:
        result = openalex_repos_for_arxiv(paper["arxiv_id"])
        checks.append({k: result[k] for k in ("source", "available")})
        for repo in result["repos"]:
            found.setdefault(repo, []).append("openalex")
    if use_paperswithcode:
        result = paperswithcode_repos(paper["arxiv_id"])
        checks.append({k: result[k] for k in ("source", "available")})
        for repo in result["repos"]:
            found.setdefault(repo, []).append("paperswithcode")
    if use_pdf and not found:
        result = arxiv_pdf_repos(paper["arxiv_id"])
        checks.append({k: result[k] for k in ("source", "available")})
        for repo in result["repos"]:
            found.setdefault(repo, []).append("arxiv-pdf")
    paper = dict(paper)
    paper["github_repos"] = sorted(found)
    paper["repo_provenance"] = {repo: sorted(set(srcs))
                                for repo, srcs in sorted(found.items())}
    paper["link_checks"] = checks
    return paper


# ------------------------------------------------------------- PDF text
def pdf_text_repos(pdf_bytes: bytes) -> list[str]:
    """GitHub repos mentioned in a PDF's text/annotation streams.

    Dependency-free extraction: inflate FlateDecode streams, pull
    literal strings from text-showing operators and /URI annotations,
    then regex-scan.  Hyperlink annotations are the reliable part --
    arXiv PDFs embed the full URL there even when the visible text is
    line-broken.  This is a link finder, not a PDF renderer.
    """
    import zlib
    chunks = [pdf_bytes]
    for m in re.finditer(rb"stream\r?\n(.*?)endstream", pdf_bytes, re.S):
        raw = m.group(1)
        try:
            chunks.append(zlib.decompress(raw))
        except zlib.error:
            chunks.append(raw)
    text_parts = []
    for chunk in chunks:
        for m in re.finditer(rb"\((?:\\.|[^\\()])*\)", chunk):
            literal = m.group(0)[1:-1]
            literal = (literal.replace(b"\\(", b"(").replace(b"\\)", b")")
                       .replace(b"\\\\", b"\\"))
            text_parts.append(literal.decode("latin1", errors="ignore"))
        text_parts.append(chunk.decode("latin1", errors="ignore"))
    return extract_github_repos("\n".join(text_parts))


def arxiv_pdf_repos(arxiv_id: str) -> dict:
    """Fetch the arXiv PDF and scan it for GitHub links.

    Heavier than HTML (MBs per paper), so collect uses it only when
    HTML/OpenAlex found nothing, or when explicitly enabled.
    """
    clean = re.sub(r"v\d+$", "", arxiv_id)
    req = urllib.request.Request(
        f"https://arxiv.org/pdf/{clean}",
        headers={"User-Agent": "quantum-circuit-platform-prototype/0.1 "
                               "(research crawler; contact: local)"})
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            data = resp.read(20_000_000)
    except urllib.error.HTTPError as exc:
        return {"source": "arxiv-pdf", "available": False,
                "status": exc.code, "repos": []}
    except Exception as exc:
        return {"source": "arxiv-pdf", "available": False,
                "status": str(exc), "repos": []}
    return {"source": "arxiv-pdf", "available": True,
            "repos": pdf_text_repos(data)}


# ------------------------------------------------------- Papers with Code
def paperswithcode_repos(arxiv_id: str) -> dict:
    """Official/implementation repos from Papers with Code.

    paperswithcode.co API v1: GET /papers/arxiv/<id> resolves the
    catalog id, then /papers/<id>/repositories lists implementations.
    Only official repos are returned when any exist (third-party
    reimplementations are noise for circuit extraction).  Legacy
    arxiv.paperswithcode.com v0 as fallback.  Best-effort.
    """
    clean = re.sub(r"v\d+$", "", arxiv_id)
    headers = {"User-Agent": "quantum-circuit-platform-prototype/0.1",
               "Accept": "application/json"}

    def get_json(url):
        req = urllib.request.Request(url, headers=headers)
        with urllib.request.urlopen(req, timeout=20) as resp:
            return json.loads(resp.read())

    repos: list[str] = []
    try:
        paper = get_json(
            f"https://paperswithcode.co/api/v1/papers/arxiv/{clean}")
        entries = get_json(
            f"https://paperswithcode.co/api/v1/papers/{paper['id']}"
            "/repositories")
        official = [e["url"] for e in entries if e.get("is_official")]
        chosen = official or [e["url"] for e in entries[:3]]
        for url in chosen:
            repos.extend(extract_github_repos(url))
    except Exception:
        pass
    if not repos:
        try:
            payload = get_json(
                f"https://arxiv.paperswithcode.com/api/v0/papers/{clean}")
            official = payload.get("official") or {}
            if official.get("url"):
                repos.extend(extract_github_repos(official["url"]))
        except Exception:
            pass
    return {"source": "paperswithcode", "available": bool(repos),
            "repos": sorted(set(repos))}
