"""Curated-first search over the per-tier QMD BM25 index.

Each tier (Synthesis, Evidence, Sources) is queried as its own QMD
collection so transcript volume cannot crowd curated results out.
Results are ordered by tier, then by QMD score within a tier.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from lexicon import index as index_mod
from lexicon.errors import LexiconError
from lexicon.vault import Vault

INDEX_HINT = "lexicon index"

TIER_ORDER: tuple[str, ...] = ("synthesis", "evidence", "sources")
TIER_DIR = {"synthesis": "Synthesis", "evidence": "Evidence", "sources": "Sources"}

DEFAULT_LIMIT = 10
MIN_LIMIT = 1
MAX_LIMIT = 50

_HEADING_RE = re.compile(r"^(#{1,6})\s+(.*?)\s*$")
_BULLET_RE = re.compile(r"^\s*[-*+]\s+")
_CLOSING_HASHES_RE = re.compile(r"\s+#+\s*$")
_DATE_RE = re.compile(
    r"\b((?:19|20)\d{2})-(0[1-9]|1[0-2])-(0[1-9]|[12][0-9]|3[01])\b"
)
_FRONTMATTER_DELIM = re.compile(r"^(---|\.\.\.)\s*$")
_FRONTMATTER_KEYS = ("date", "created", "synthesized", "published")


def _first_date(text: str) -> str | None:
    match = _DATE_RE.search(text or "")
    return match.group(0) if match else None


def read_frontmatter(text: str) -> dict:
    """Parse simple ``key: value`` pairs from a leading ``---`` block."""
    fields: dict[str, str] = {}
    lines = (text or "").splitlines()
    if not lines or lines[0].strip() != "---":
        return fields
    for line in lines[1:]:
        if _FRONTMATTER_DELIM.match(line):
            break
        if ":" not in line:
            continue
        key, _, value = line.partition(":")
        key = key.strip()
        if not key or not re.fullmatch(r"[A-Za-z0-9_-]+", key):
            continue
        value = value.strip().strip("'\"").strip()
        fields[key] = value
    return fields


def _nearest_heading(lines: list[str], line_no: int) -> str | None:
    """Return the nearest heading at or above a 1-based line number."""
    upper = min(max(line_no, 1), len(lines))
    for pos in range(upper - 1, -1, -1):
        match = _HEADING_RE.match(lines[pos])
        if match:
            return _CLOSING_HASHES_RE.sub("", match.group(2)).strip()
    return None


def _frontmatter_date(fields: dict) -> str | None:
    for key in _FRONTMATTER_KEYS:
        if key in fields:
            found = _first_date(fields[key])
            if found:
                return found
    return None


def resolve_hit_date(text: str, line_no: int, filename: str,
                     tier: str) -> str | None:
    """Resolve a hit date: Evidence bullet line, frontmatter, filename, else None.

    Only an Evidence bullet (a Markdown list item) on the hit line takes
    precedence. Prose or transcript lines that merely contain a date never
    override frontmatter or filename dates, in any tier.
    """
    lines = (text or "").splitlines()
    if tier == "evidence" and 1 <= line_no <= len(lines):
        line = lines[line_no - 1]
        if _BULLET_RE.match(line):
            found = _first_date(line)
            if found:
                return found
    fields = read_frontmatter(text)
    found = _frontmatter_date(fields)
    if found:
        return found
    return _first_date(Path(filename).stem)


def _synthesis_stamp(vault: Vault, area: str | None) -> str | None:
    if not area:
        return None
    path = vault.root / "Synthesis" / f"{area}.md"
    if not path.is_file():
        return None
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return None
    fields = read_frontmatter(text)
    if "synthesized" in fields:
        stamp = _first_date(fields["synthesized"])
        if stamp:
            return stamp
    for line in text.splitlines():
        key, sep, value = line.partition(":")
        if sep and key.strip().lower() == "synthesized":
            stamp = _first_date(value)
            if stamp:
                return stamp
    return None


def _map_hit(vault: Vault, collection: str, hit: dict) -> tuple[str, Path] | None:
    """Map ``qmd://<tier>/<rest>`` to ``(rel, abspath)``. None when invalid."""
    file_ref = hit.get("file", "")
    prefix = f"qmd://{collection}/"
    if not isinstance(file_ref, str) or not file_ref.startswith(prefix):
        return None
    rest = file_ref[len(prefix):]
    if not rest:
        return None
    tier_dir = TIER_DIR.get(collection)
    if tier_dir is None:
        return None
    rel = Vault.normalize_rel(f"{tier_dir}/{rest}")
    try:
        path = vault.resolve_path(rel)
    except LexiconError:
        return None
    if not path.is_file():
        return None
    return rel, path


def _enrich_hit(vault: Vault, tier: str, rel: str, path: Path, hit: dict) -> dict:
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        text = ""
    lines = text.splitlines()
    try:
        line_no = int(hit.get("line", 1))
    except (TypeError, ValueError):
        line_no = 1
    line_no = max(line_no, 1)
    fields = read_frontmatter(text)
    try:
        score = float(hit.get("score", 0.0))
    except (TypeError, ValueError):
        score = 0.0
    date = resolve_hit_date(text, line_no, path.name, tier)
    newer = False
    if tier == "evidence" and date is not None:
        stamp = _synthesis_stamp(vault, vault.area_of(rel))
        newer = stamp is not None and date > stamp
    return {
        "tier": tier,
        "path": rel,
        "score": score,
        "title": hit.get("title"),
        "line": line_no,
        "heading": _nearest_heading(lines, line_no),
        "date": date,
        "snippet": hit.get("snippet", ""),
        "uncurated": tier == "sources",
        "newer_than_synthesis": newer,
        "_area": vault.source_area(rel),
        "_fm_area": fields.get("area"),
    }


def _query_raw_hits(vault: Vault, query: str, collection: str,
                    limit: int) -> list[dict]:
    """Return the raw QMD hit dicts for one collection (score order)."""
    verb = "query" if vault.config.search_mode == "hybrid" else "search"
    proc = index_mod.run_qmd(
        vault, [verb, query, "-c", collection, "--json", "-n", str(limit)])
    if proc.returncode != 0:
        raise LexiconError(
            "qmd_failed", f"qmd {verb} failed: {(proc.stderr or '').strip()}"
        )
    raw = (proc.stdout or "").strip()
    if not raw:
        return []
    try:
        payload = json.loads(raw)
    except ValueError as exc:
        raise LexiconError("qmd_failed", "qmd search returned invalid JSON") from exc
    if not isinstance(payload, list):
        raise LexiconError("qmd_failed", "qmd search returned invalid JSON")
    return [hit for hit in payload if isinstance(hit, dict)]


def _enrich_raw_hits(vault: Vault, collection: str,
                     raw_hits: list[dict]) -> list[dict]:
    """Map, enrich, and score-sort raw QMD hits, dropping stale files."""
    results: list[dict] = []
    for hit in raw_hits:
        mapped = _map_hit(vault, collection, hit)
        if mapped is None:
            continue
        rel, path = mapped
        results.append(_enrich_hit(vault, collection, rel, path, hit))
    results.sort(key=lambda item: item["score"], reverse=True)
    return results


def _run_collection_query(vault: Vault, query: str, collection: str,
                           limit: int) -> list[dict]:
    raw_hits = _query_raw_hits(vault, query, collection, limit)
    return _enrich_raw_hits(vault, collection, raw_hits)[:limit]


_AREA_PAGE_SIZE = MAX_LIMIT
_AREA_FETCH_CAP = 10000


def _run_collection_query_area(vault: Vault, query: str, collection: str,
                               need: int, area: str) -> list[dict]:
    """Return up to ``need`` in-area hits for one collection.

    QMD ranks before Lexicon filters, so a single capped query can bury
    in-area hits below any number of higher-scoring out-of-area hits.
    Page with a growing ``-n`` until enough in-area hits are found, QMD
    returns fewer hits than requested (the collection is covered), or a
    safety cap is reached.
    """
    if need <= 0:
        return []
    requested = _AREA_PAGE_SIZE
    while True:
        raw_hits = _query_raw_hits(vault, query, collection, requested)
        filtered = _apply_area(
            _enrich_raw_hits(vault, collection, raw_hits), area)
        if (len(filtered) >= need or len(raw_hits) < requested
                or requested >= _AREA_FETCH_CAP):
            return filtered[:need]
        requested = min(requested * 2, _AREA_FETCH_CAP)


def _strip_internal(result: dict) -> dict:
    return {key: value for key, value in result.items()
            if not key.startswith("_")}


def _apply_area(results: list[dict], area: str | None) -> list[dict]:
    if area is None:
        return results
    return [item for item in results
            if item["_area"] == area or item["_fm_area"] == area]


def search_vault(vault: Vault, query: str, *, scope: str = "default",
                 limit: int = DEFAULT_LIMIT,
                 area: str | None = None) -> dict:
    """Run curated-first search and return the machine-readable response."""
    if scope not in ("default", "synthesis", "evidence", "sources", "all"):
        raise LexiconError("invalid_scope", f"unknown scope: {scope}")
    if not isinstance(limit, int) or isinstance(limit, bool) or not (
            MIN_LIMIT <= limit <= MAX_LIMIT):
        raise LexiconError(
            "invalid_limit", f"--limit must be an integer {MIN_LIMIT}..{MAX_LIMIT}")
    if not index_mod.index_exists(vault):
        raise LexiconError(
            "index_missing",
            f"search index not found (hint: run `{INDEX_HINT}`)",
        )
    # When --area is supplied, out-of-area hits must not consume the limit
    # or suppress the Sources fill. Page each tier until enough in-area
    # hits are found or the collection is covered, filter each tier first,
    # then apply tier ordering, the overall limit, and the default
    # Sources-fill decision.
    if area is None:
        if scope == "default":
            synth = _run_collection_query(vault, query, "synthesis", limit)
            evid = _run_collection_query(vault, query, "evidence", limit)
            curated = (synth + evid)[:limit]
            if len(curated) < limit:
                remaining = limit - len(curated)
                curated.extend(_run_collection_query(
                    vault, query, "sources", remaining)[:remaining])
            results = curated
        elif scope in TIER_ORDER:
            results = _run_collection_query(vault, query, scope, limit)[:limit]
        else:  # scope == "all"
            results = []
            for tier in TIER_ORDER:
                results.extend(
                    _run_collection_query(vault, query, tier, limit))
            results = results[:limit]
    elif scope == "default":
        synth = _run_collection_query_area(
            vault, query, "synthesis", limit, area)
        evid = _run_collection_query_area(
            vault, query, "evidence", limit - len(synth), area)
        curated = (synth + evid)[:limit]
        if len(curated) < limit:
            remaining = limit - len(curated)
            curated.extend(_run_collection_query_area(
                vault, query, "sources", remaining, area)[:remaining])
        results = curated
    elif scope in TIER_ORDER:
        results = _run_collection_query_area(
            vault, query, scope, limit, area)[:limit]
    else:  # scope == "all"
        results = []
        for tier in TIER_ORDER:
            need = limit - len(results)
            if need <= 0:
                break
            results.extend(_run_collection_query_area(
                vault, query, tier, need, area)[:need])
        results = results[:limit]
    freshness = index_mod.compute_freshness(vault)
    return {
        "ok": True,
        "query": query,
        "scope": scope,
        "results": [_strip_internal(item) for item in results],
        "index": {
            "indexed_at": freshness["indexed_at"],
            "stale": freshness["stale"],
        },
    }
