"""Quality-aware search and extraction routing over Hermes web providers."""
from __future__ import annotations

import asyncio
import inspect
import ipaddress
import math
import re
from dataclasses import dataclass
from typing import Any, Dict, Iterable, List, Mapping, Sequence
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

_TRACKING_PREFIXES = ("utm_",)
_TRACKING_KEYS = {"fbclid", "gclid", "yclid", "mc_cid", "mc_eid"}
_HOST_RE = re.compile(r"[\w-]+(?:\.[\w-]+)*\.?")
_SITE_RE = re.compile(r"(?:^|\s)site:([^\s]+)", re.I)
_TOKEN_RE = re.compile(r"[\w\-]+", re.UNICODE)
_AUTH_RE = re.compile(
    r"\b(official|documentation|docs|официаль\w*|документац\w*|закон\w*|"
    r"курс\w*|цен\w*|тариф\w*|runtime|model|модел\w*)\b",
    re.I,
)
_AUTHORITY_HINTS = (
    (re.compile(r"\b(telegram\s+bot\s+api|телеграм\w*\s+bot\s+api)\b", re.I), "core.telegram.org"),
    (re.compile(r"\b(hermes\s+agent|nous\s*research\s+hermes)\b", re.I), "hermes-agent.nousresearch.com"),
    (re.compile(r"\b(openai|chatgpt)\b", re.I), "openai.com"),
    (re.compile(r"\b(python\s+docs?|python\s+documentation)\b", re.I), "docs.python.org"),
    (re.compile(r"\b(банк\s+россии|центральн\w*\s+банк\w*\s+росси\w*|цб\s*рф|cbr)\b", re.I), "cbr.ru"),
)
_STOP = {
    "the", "a", "an", "and", "or", "to", "of", "for", "in", "on", "is",
    "и", "в", "на", "для", "по", "как", "что", "это", "с", "из", "к",
    "site", "official", "официальный", "официальная", "официальное",
}


@dataclass
class SearchDiagnostics:
    providers: List[str]
    raw_counts: Dict[str, int]
    site_filter: str | None
    cross_checked: bool
    quality_reasons: List[str]


def _provider_name(provider: Any) -> str:
    return str(getattr(provider, "NAME", provider.__class__.__name__)).lower()


def _tokens(value: str) -> set[str]:
    return {
        token.lower()
        for token in _TOKEN_RE.findall(_SITE_RE.sub(" ", value or ""))
        if len(token) > 1 and token.lower() not in _STOP
    }


def _stems(value: str) -> set[str]:
    # Quality gate only: 5-char prefixes so inflections match («интеграции/интеграция», «брендов/бренда»).
    # Ranking keeps exact tokens, otherwise loose matches outrank the primary's own order.
    return {token[:5] for token in _tokens(value)}


def _site_filter(query: str) -> str | None:
    match = _SITE_RE.search(query or "")
    if not match:
        return None
    raw = match.group(1).strip().lower()
    if "://" not in raw:
        raw = "https://" + raw
    host = urlsplit(raw).hostname or ""
    return host[4:] if host.startswith("www.") else host


def _authority_site(query: str) -> str | None:
    explicit = _site_filter(query)
    if explicit:
        return explicit
    if not _AUTH_RE.search(query or ""):
        return None
    for pattern, host in _AUTHORITY_HINTS:
        if pattern.search(query or ""):
            return host
    return None


def _query_with_site(query: str, site: str | None) -> str:
    if not site or _site_filter(query):
        return query
    return f"{query} site:{site}"


def _host_matches(host: str, wanted: str | None) -> bool:
    if not wanted:
        return True
    host = host.lower()
    return host == wanted or host.endswith("." + wanted)


def _valid_host(host: str) -> bool:
    # Browsers read "evil.example\.docs.python.org" as evil.example, urlsplit does not.
    if ":" in host:
        try:
            return bool(ipaddress.IPv6Address(host))
        except ValueError:
            return False
    return _HOST_RE.fullmatch(host) is not None


def canonical_url(url: str) -> str:
    try:
        parts = urlsplit((url or "").strip())
        host, port = (parts.hostname or "").lower(), parts.port
    except ValueError:
        return ""
    # "https://docs.python.org:x@evil.example/" really points at evil.example.
    if parts.scheme not in {"http", "https"} or not _valid_host(host) or "@" in parts.netloc:
        return ""
    if host.startswith("www."):
        host = host[4:]
    netloc = f"[{host}]" if ":" in host else host
    if port is not None:
        netloc = f"{netloc}:{port}"
    query = [
        (k, v)
        for k, v in parse_qsl(parts.query, keep_blank_values=True)
        if k.lower() not in _TRACKING_KEYS
        and not any(k.lower().startswith(prefix) for prefix in _TRACKING_PREFIXES)
    ]
    path = parts.path or "/"
    if path != "/":
        path = path.rstrip("/")
    return urlunsplit((parts.scheme.lower(), netloc, path, urlencode(query), ""))


def _extract_hits(response: Any) -> List[Dict[str, Any]]:
    if not isinstance(response, Mapping):
        return []
    data = response.get("data")
    if isinstance(data, Mapping):
        hits = data.get("web") or data.get("results") or []
    else:
        hits = response.get("web") or response.get("results") or []
    return [dict(item) for item in hits if isinstance(item, Mapping)]


def _clean_hits(response: Any, query: str) -> List[Dict[str, Any]]:
    wanted = _site_filter(query)
    cleaned: List[Dict[str, Any]] = []
    seen: set[str] = set()
    for item in _extract_hits(response):
        url = canonical_url(str(item.get("url") or ""))
        title = str(item.get("title") or "").strip()
        description = str(item.get("description") or item.get("snippet") or "").strip()
        if not url or not title:
            continue
        host = (urlsplit(url).hostname or "")
        if not _host_matches(host, wanted):
            continue
        if url in seen:
            continue
        seen.add(url)
        cleaned.append({"url": url, "title": title, "description": description})
    return cleaned


def _lexical_score(query_tokens: set[str], hit: Mapping[str, Any], tokenize=_tokens) -> float:
    if not query_tokens:
        return 0.0
    hay = tokenize(" ".join(str(hit.get(k) or "") for k in ("title", "description", "url")))
    return len(query_tokens & hay) / len(query_tokens)


# 2026-11-10: per-hit snippet cap. Parallel excerpts ran to 40k chars per hit (p50 1.7k); search is for
# picking sources — the full page goes through web_extract. Saves ~44% of web_search context.
MAX_DESCRIPTION_CHARS = 1500


def _cap_description(text: str) -> str:
    text = str(text or "").strip()
    if len(text) <= MAX_DESCRIPTION_CHARS:
        return text
    cut = text[:MAX_DESCRIPTION_CHARS]
    space = cut.rfind(" ")
    if space > MAX_DESCRIPTION_CHARS * 0.8:
        cut = cut[:space]
    return cut.rstrip() + " …"


def merge_ranked(query: str, provider_hits: Sequence[tuple[str, Sequence[Mapping[str, Any]]]], limit: int) -> List[Dict[str, Any]]:
    query_tokens = _tokens(query)
    wanted = _site_filter(query)
    merged: Dict[str, Dict[str, Any]] = {}
    for provider, hits in provider_hits:
        for rank, hit in enumerate(hits, 1):
            url = canonical_url(str(hit.get("url") or ""))
            if not url or not _host_matches((urlsplit(url).hostname or ""), wanted):
                continue
            entry = merged.setdefault(
                url,
                {
                    "url": url,
                    "title": str(hit.get("title") or "").strip(),
                    "description": str(hit.get("description") or "").strip(),
                    "_score": 0.0,
                    "_providers": [],
                },
            )
            entry["_score"] += 1.0 / (20.0 + rank)
            entry["_score"] += 0.08 * _lexical_score(query_tokens, hit)
            if wanted:
                entry["_score"] += 0.20
            if provider not in entry["_providers"]:
                entry["_providers"].append(provider)
            if len(str(hit.get("description") or "")) > len(entry["description"]):
                entry["description"] = str(hit.get("description") or "").strip()
            if len(str(hit.get("title") or "")) > len(entry["title"]):
                entry["title"] = str(hit.get("title") or "").strip()
    ordered = sorted(merged.values(), key=lambda x: (-x["_score"], x["url"]))[: max(1, int(limit))]
    return [
        {
            "url": item["url"],
            "title": item["title"],
            "description": _cap_description(item["description"]),
            "providers": item["_providers"],
        }
        for item in ordered
    ]


def search_quality(query: str, hits: Sequence[Mapping[str, Any]], requested_limit: int) -> tuple[bool, List[str]]:
    reasons: List[str] = []
    wanted = _site_filter(query)
    if not hits:
        return False, ["no_valid_results"]
    minimum = min(max(1, int(requested_limit)), 3)
    if len(hits) < minimum:
        reasons.append("too_few_results")
    if wanted and any(not _host_matches(urlsplit(str(h.get("url") or "")).hostname or "", wanted) for h in hits):
        reasons.append("site_filter_violation")
    query_stems = _stems(query)
    top_overlap = _lexical_score(query_stems, hits[0], _stems)
    if top_overlap < 0.12:
        reasons.append("low_topical_overlap")
    # One on-topic hit over two off-topic ones (e.g. translate.google.com, paste sites) is junk, not an answer.
    if len(hits) >= 3 and sum(_lexical_score(query_stems, h, _stems) >= 1 / 3 for h in hits[:3]) < 2:
        reasons.append("low_topical_consensus")
    return not reasons, reasons


class KlavaWebRouterCore:
    """Composite provider over Hermes-native provider instances."""

    NAME = "klava-router-v2"
    DISPLAY_NAME = "Klava Web Router v2"
    EXTRACT = True
    KEYLESS = True

    def __init__(
        self,
        search_primary: Any,
        search_crosscheck: Any,
        search_rescue: Any,
        extract_primary: Any,
        extract_fallbacks: Sequence[Any],
        precision_budget: Any | None = None,
    ):
        self.search_primary = search_primary
        self.search_crosscheck = search_crosscheck
        self.search_rescue = search_rescue
        self.extract_primary = extract_primary
        self.extract_fallbacks = list(extract_fallbacks)
        self.precision_budget = precision_budget

    def _reserve(self, credits: int) -> bool:
        """Take credits before the call, so parallel calls cannot pass the hard stop."""
        if self.precision_budget is None:
            return True
        if not self.precision_budget.can_spend(credits):
            return False
        try:
            self.precision_budget.spend(credits)
        except RuntimeError:  # BudgetExhausted: another call took the last credits
            return False
        return True

    def _call_search(self, provider: Any, query: str, limit: int) -> tuple[str, List[Dict[str, Any]]]:
        name = _provider_name(provider)
        try:
            response = provider.search(query, limit=max(limit, 5))
        except Exception:
            return name, []
        # 2026-12-10: Hermes keyless failover may hand the request to another vendor and reports it as
        # data.served_by; label it ("parallel>exa") so diagnostics show who actually answered.
        data = response.get("data") if isinstance(response, Mapping) else None
        served_by = str(data.get("served_by") or "").lower() if isinstance(data, Mapping) else ""
        if served_by and served_by != name:
            name = f"{name}>{served_by}"
        return name, _clean_hits(response, query)

    def search(self, query: str, limit: int = 5) -> Dict[str, Any]:
        authority_site = _authority_site(query)
        routed_query = _query_with_site(query, authority_site)
        primary_name, primary_hits = self._call_search(self.search_primary, routed_query, limit)
        provider_hits: List[tuple[str, List[Dict[str, Any]]]] = [(primary_name, primary_hits)]
        merged = merge_ranked(routed_query, provider_hits, limit)
        okay, reasons = search_quality(routed_query, merged, limit)
        must_crosscheck = (
            bool(_AUTH_RE.search(query or ""))
            or bool(_site_filter(query))
            or (query or "").count('"') >= 2
            or not okay
        )
        # 2026-09-28: the keyless second index (Keenable) cross-checks first — zero cost, no monthly cap;
        # the Tavily allowance is spent only when both free indexes stay weak, so it lasts the month.
        if must_crosscheck:
            name, hits = self._call_search(self.search_rescue, routed_query, limit)
            provider_hits.append((name, hits))
            merged = merge_ranked(routed_query, provider_hits, limit)
            okay, reasons = search_quality(routed_query, merged, limit)
        if not okay and self._reserve(1):
            name, hits = self._call_search(self.search_crosscheck, routed_query, limit)
            provider_hits.append((name, hits))
            merged = merge_ranked(routed_query, provider_hits, limit)
            okay, reasons = search_quality(routed_query, merged, limit)
        elif not okay:
            reasons = list(reasons) + ["precision_free_budget_exhausted"]
        diagnostics = SearchDiagnostics(
            providers=[name for name, _ in provider_hits],
            raw_counts={name: len(hits) for name, hits in provider_hits},
            site_filter=authority_site,
            cross_checked=len(provider_hits) > 1,
            quality_reasons=reasons,
        )
        return {
            "success": bool(merged),
            "data": {
                "web": merged,
                "router": diagnostics.__dict__,
            },
            "error": None if merged else "No relevant results after quality-aware routing",
        }

    @staticmethod
    async def _maybe_await(value: Any) -> Any:
        return await value if inspect.isawaitable(value) else value

    @staticmethod
    def _normalize_extract_rows(value: Any) -> List[Dict[str, Any]]:
        if isinstance(value, Mapping):
            value = value.get("results") or value.get("data") or []
        return [dict(row) for row in (value or []) if isinstance(row, Mapping)]

    @staticmethod
    def _extract_is_good(row: Mapping[str, Any] | None) -> bool:
        if not row or row.get("error"):
            return False
        content = str(row.get("content") or row.get("markdown") or "").strip()
        return len(content) >= 200

    async def _call_extract(self, provider: Any, urls: Sequence[str], **kwargs: Any) -> List[Dict[str, Any]]:
        try:
            value = provider.extract(list(urls), **kwargs)
            return self._normalize_extract_rows(await self._maybe_await(value))
        except Exception as exc:
            return [{"url": url, "title": "", "content": "", "error": f"{_provider_name(provider)}: {exc}"} for url in urls]

    async def extract(self, urls: List[str], **kwargs: Any) -> List[Dict[str, Any]]:
        unique = list(dict.fromkeys(str(url) for url in urls))
        primary_cost = max(1, math.ceil(len(unique) / 5)) if unique else 0
        use_primary = bool(unique) and self._reserve(primary_cost)
        if use_primary:
            primary_rows = await self._call_extract(self.extract_primary, unique, **kwargs)
        else:
            primary_rows = []
        by_url = {str(row.get("url") or row.get("source_url") or ""): row for row in primary_rows}
        output: List[Dict[str, Any]] = []
        for url in unique:
            row = by_url.get(url)
            providers = [_provider_name(self.extract_primary)] if use_primary else []
            best = row
            if not self._extract_is_good(best):
                for provider in self.extract_fallbacks:
                    providers.append(_provider_name(provider))
                    candidates = await self._call_extract(provider, [url], **kwargs)
                    candidate = candidates[0] if candidates else None
                    if candidate and len(str(candidate.get("content") or candidate.get("markdown") or "")) > len(str((best or {}).get("content") or (best or {}).get("markdown") or "")):
                        best = candidate
                    if self._extract_is_good(candidate):
                        best = candidate
                        break
            if best is None:
                best = {"url": url, "title": "", "content": "", "error": "all extract providers failed"}
            result: Dict[str, Any] = dict(best)
            result["url"] = result.get("url") or url
            result["providers"] = providers
            if not self._extract_is_good(result) and not result.get("error"):
                result["error"] = "content too short after all extraction fallbacks"
            output.append(result)
        return output
