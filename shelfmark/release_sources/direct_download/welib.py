"""Welib search and download.

Welib runs a fork of Anna's Archive's code: books are addressed by MD5 (``/md5/<md5>``)
and the free download is the same ``/slow_download/<md5>/0/0`` countdown page. Its pages
are its own design, though, so search results are read here rather than with the Anna's
Archive table parser. Before this provider, Welib could only download results that Anna's
Archive found; now it searches by itself, on every mirror the user lists.

A search result is one ``div.book-card`` per file::

    <div class="... book-card ...">
      <a href="https://welib.example/md5/<md5>"><img data-title=... src=...></a>
      <a href="https://welib.example/md5/<md5>"><h2>Title</h2></a>
      <p><a href="/search?q=...">Author</a></p>
      <div><span class="uppercase">epub · PDF</span><span>· English</span>
           <span>· 2008</span><span>· 0.4 MB</span></div>
      <span data-ext="EPUB" data-md5="<md5>">Download</span>
    </div>
"""

import re
from typing import TYPE_CHECKING
from urllib.parse import quote_plus, urljoin, urlparse

from bs4 import Tag

from shelfmark.bypass.challenge import challenge_marker
from shelfmark.core import search_deadline
from shelfmark.core.config import config
from shelfmark.core.logger import setup_logger
from shelfmark.core.models import SearchFilters
from shelfmark.download import network
from shelfmark.release_sources.direct_download.common import (
    ParsedSearchResult,
    get_attr,
    normalize_size,
    parse_search_page,
)
from shelfmark.release_sources.direct_download.search_mirrors import MirrorPool

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path
    from threading import Event

    from shelfmark.core.search_plan import ReleaseSearchPlan
    from shelfmark.metadata_providers import BookMetadata
    from shelfmark.release_sources import BrowseRecord

logger = setup_logger(__name__)

PROVIDER_ID = "welib"
DISPLAY_NAME = "Welib"

_MD5_PATTERN = re.compile(r"/md5/([0-9a-f]{32})(?:[/?#]|$)", re.IGNORECASE)
_SIZE_PATTERN = re.compile(r"^\d+(?:[.,]\d+)?\s*[KMGT]?B$", re.IGNORECASE)
_YEAR_PATTERN = re.compile(r"^\d{4}$")
_SEPARATOR = "·"
# The header search box is on every Welib page and on no Cloudflare or parked page.
_SITE_PAGE_MARKER = "header-search-q"
# Welib's own "verify you are human" page has the search box too, plus this script. The
# page is translated, so its text is no use as a marker.
_CAPTCHA_MARKER = "js.hcaptcha.com"
_RESULT_MARKER = "book-card"


def _mirror_pool() -> MirrorPool:
    from shelfmark.core import mirrors

    return MirrorPool(PROVIDER_ID, DISPLAY_NAME, mirrors.get_welib_mirrors())


def _is_switched_on() -> bool:
    """Whether Welib's toggle in Download Sources -> Slow downloads is on.

    One toggle covers both uses of Welib: downloading Anna's Archive results, and now
    searching. With nothing saved, the toggle's default (``ALLOW_USE_WELIB``) applies.
    """
    entries = config.get("SOURCE_PRIORITY")
    if isinstance(entries, list):
        for entry in entries:
            if isinstance(entry, dict) and entry.get("id") == PROVIDER_ID:
                return bool(entry.get("enabled", True))
    from shelfmark.config.env import _LEGACY_ALLOW_USE_WELIB

    return _LEGACY_ALLOW_USE_WELIB


def _search_path(query: str) -> str:
    return f"/search?q={quote_plus(query)}"


def _search_page_problem(html: str) -> str | None:
    """Why a search answer is not a Welib results page, or None when it is one."""
    if _CAPTCHA_MARKER in html and _RESULT_MARKER not in html:
        return "Welib asked for a human verification (hCaptcha), which Shelfmark cannot complete."
    if _SITE_PAGE_MARKER in html:
        return None
    if challenge_marker(html):
        return (
            "Welib answered with a protection challenge that was not cleared "
            f"(marker={challenge_marker(html)!r}). Check that the bypass is enabled and working."
        )
    return "Welib answered with a page that is not a Welib page (parked or moved domain?)."


def md5_from_record_id(record_id: str) -> str | None:
    """The MD5 a ``welib:<md5>`` record (or a bare MD5) points at."""
    md5 = record_id.removeprefix(f"{PROVIDER_ID}:").lower()
    return md5 if re.fullmatch(r"[0-9a-f]{32}", md5) else None


def _text(tag: Tag | None) -> str | None:
    if not isinstance(tag, Tag):
        return None
    text = " ".join(tag.get_text(" ", strip=True).split())
    return text or None


def _details(card: Tag) -> dict[str, str]:
    """Read the "epub · PDF · English · 2008 · 0.4 MB" line into named fields.

    The spans carry no labels, so each one is recognised by its shape. The first span is
    the file's own format, followed by formats Welib can convert it to.
    """
    details: dict[str, str] = {}
    format_span = card.select_one("span.uppercase")
    if isinstance(format_span, Tag):
        first = (_text(format_span) or "").split(_SEPARATOR)[0].strip()
        if first:
            details["format"] = first.lower()
        siblings = format_span.find_next_siblings("span")
    else:
        siblings = []
    for span in siblings:
        value = (_text(span) or "").strip(f" {_SEPARATOR}")
        if not value:
            continue
        if _SIZE_PATTERN.match(value):
            details.setdefault("size", normalize_size(value))
        elif _YEAR_PATTERN.match(value):
            details.setdefault("year", value)
        else:
            details.setdefault("language", value)
    return details


def _extract_search_result(card: Tag, base_url: str) -> ParsedSearchResult | None:
    """Extract one Welib book card for the shared parser."""
    title_link = next(
        (
            anchor
            for anchor in card.find_all("a", href=True)
            if isinstance(anchor, Tag) and anchor.find("h2") is not None
        ),
        None,
    )
    if title_link is None:
        return None
    page_url = urljoin(base_url + "/", get_attr(title_link, "href") or "")
    match = _MD5_PATTERN.search(urlparse(page_url).path)
    title = _text(title_link.find("h2"))
    if not match or not title:
        return None
    md5 = match.group(1).lower()

    details = _details(card)
    # The download badge names the file's format exactly; the details line is a fallback.
    badge = card.select_one("[data-ext][data-md5]")
    badge_format = get_attr(badge, "data-ext") if isinstance(badge, Tag) else None
    book_format = (badge_format or details.get("format") or "").lower()
    if not book_format:
        return None

    author_link = card.select_one("p a[href*='/search']")
    cover = card.select_one("img")
    preview = get_attr(cover, "src") if isinstance(cover, Tag) else None
    if preview and not preview.startswith("data:"):
        preview = urljoin(base_url + "/", preview)
    else:
        preview = None

    return ParsedSearchResult(
        key=md5,
        record_id=f"{PROVIDER_ID}:{md5}",
        title=title,
        formats=(book_format,),
        author=_text(author_link) if isinstance(author_link, Tag) else None,
        year=details.get("year"),
        language=details.get("language"),
        size=details.get("size"),
        preview=preview,
        content="book (unknown)",
        source_url=f"{base_url}/md5/{md5}",
    )


def parse_search_results(
    html: str, filters: SearchFilters | None, base_url: str
) -> list[BrowseRecord]:
    """Parse a Welib search page into one record per file."""
    return parse_search_page(
        html,
        filters,
        provider_id=PROVIDER_ID,
        item_selector="div.book-card",
        extract_item=lambda card: _extract_search_result(card, base_url.rstrip("/")),
    )


class WelibProvider:
    """Welib provider: searches Welib's mirrors and downloads through its slow download."""

    id = PROVIDER_ID
    display_name = DISPLAY_NAME

    def __init__(self) -> None:
        self._last_search_type = "title_author"

    @property
    def last_search_type(self) -> str:
        return self._last_search_type

    def is_enabled(self) -> bool:
        # Welib is behind Cloudflare, so without the bypass a search can only fail.
        return (
            bool(_mirror_pool()) and bool(config.get("USE_CF_BYPASS", True)) and _is_switched_on()
        )

    def handles(self, url: str) -> bool:
        return _mirror_pool().owns(url)

    # --- Search ---

    def _search_query(
        self, pool: MirrorPool, query: str, filters: SearchFilters
    ) -> list[BrowseRecord]:
        logger.debug("Searching Welib: %s", query)
        page = pool.fetch(_search_path(query), check=_search_page_problem)
        return parse_search_results(page.html, filters, page.base_url)

    def _queries(self, plan: ReleaseSearchPlan, *, expand_search: bool) -> list[tuple[str, str]]:
        """(search type, query) pairs: the ISBN first, then title + author variants."""
        queries: list[tuple[str, str]] = []
        if not expand_search and plan.isbn_candidates:
            queries.append(("isbn", plan.isbn_candidates[0]))
        for variant in plan.grouped_title_variants:
            query = f"{variant.title} {plan.author}".strip()
            if query and ("title_author", query) not in queries:
                queries.append(("title_author", query))
        return queries

    def search(
        self,
        book: BookMetadata,
        plan: ReleaseSearchPlan,
        *,
        expand_search: bool = False,
        content_type: str = "ebook",
    ) -> list[BrowseRecord]:
        """Search Welib: an ISBN hit wins, otherwise title + author variants are merged."""
        del book, content_type
        pool = _mirror_pool()
        if not pool:
            return []

        if plan.source_filters is not None:
            self._last_search_type = "manual"
            if not plan.manual_query:
                return []
            return self._search_query(pool, plan.manual_query, plan.source_filters)

        filters = SearchFilters(lang=plan.languages)
        seen: set[str] = set()
        results: list[BrowseRecord] = []
        for search_type, query in self._queries(
            plan, expand_search=expand_search or bool(plan.manual_query)
        ):
            if search_deadline.expired():
                logger.info("Release search budget spent; skipping remaining Welib queries")
                break
            records = self._search_query(pool, query, filters)
            if search_type == "isbn":
                if records:
                    self._last_search_type = "isbn"
                    return records
                continue
            self._last_search_type = "title_author"
            for record in records:
                if record.id not in seen:
                    seen.add(record.id)
                    results.append(record)
        return results

    # --- Download ---

    def download(
        self,
        book_info: BrowseRecord,
        book_path: Path,
        progress_callback: Callable[[float], None] | None,
        cancel_flag: Event | None,
        status_callback: Callable[[str, str | None], None] | None,
    ) -> str | None:
        """Download a Welib file through its slow download, trying each mirror in turn."""
        # Imported here: the Anna's Archive module is large and Welib only needs its
        # slow-download resolver (countdown, partner link) at download time.
        from shelfmark.release_sources.direct_download import annas_archive

        md5 = md5_from_record_id(book_info.id)
        if md5 is None:
            msg = f"Welib record {book_info.id!r} does not name an MD5"
            raise RuntimeError(msg)
        if not self.is_enabled():
            msg = "Welib is not enabled"
            raise RuntimeError(msg)

        pool = _mirror_pool()
        for index, base_url in enumerate(pool.ordered(), start=1):
            if cancel_flag and cancel_flag.is_set():
                return None
            result = annas_archive.try_download_url(
                f"{base_url}/slow_download/{md5}/0/0",
                PROVIDER_ID,
                book_info,
                book_path,
                progress_callback,
                cancel_flag,
                status_callback,
                network.AAMirrorSelector(),
                f"Welib (Server #{index})",
            )
            if result:
                return result
        return None
