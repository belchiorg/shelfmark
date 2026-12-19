"""LibGen search and download inside Direct Download.

Libgen already has a release source of its own (``release_sources/libgen``). This
provider puts the same catalogue search and ``ads.php`` download into Direct Download,
so searching there finds books without Anna's Archive. Both share the scraper and the
download code, and both follow the same switch: Settings -> Libgen Search.
"""

from dataclasses import replace
from typing import TYPE_CHECKING

from shelfmark.core import mirrors
from shelfmark.core.config import config
from shelfmark.core.logger import setup_logger
from shelfmark.release_sources.direct_download.common import (
    book_matches_requested_languages,
    get_supported_formats,
    normalize_requested_languages,
)
from shelfmark.release_sources.direct_download.search_mirrors import MirrorPool
from shelfmark.release_sources.libgen import scraper
from shelfmark.release_sources.libgen.handler import download_md5
from shelfmark.release_sources.libgen.source import (
    DEFAULT_MAX_RESULTS,
    build_query_candidates,
    coerce_positive_int,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable
    from pathlib import Path
    from threading import Event

    from shelfmark.core.search_plan import ReleaseSearchPlan
    from shelfmark.metadata_providers import BookMetadata
    from shelfmark.release_sources import BrowseRecord

logger = setup_logger(__name__)

PROVIDER_ID = "libgen"
DISPLAY_NAME = "LibGen"


def _mirror_pool() -> MirrorPool:
    return MirrorPool(PROVIDER_ID, DISPLAY_NAME, mirrors.get_libgen_mirrors())


def md5_from_record_id(record_id: str) -> str | None:
    """The MD5 a ``libgen:<md5>`` record (or a bare MD5) points at."""
    md5 = record_id.removeprefix(f"{PROVIDER_ID}:").lower()
    return md5 if len(md5) == 32 and all(c in "0123456789abcdef" for c in md5) else None


def _keep(
    records: Iterable[BrowseRecord], languages: list[str] | None, formats: list[str] | None
) -> list[BrowseRecord]:
    """Apply Direct Download's language and format filters, and claim the records."""
    requested_languages = normalize_requested_languages(languages)
    requested_formats = {value.casefold() for value in (formats or get_supported_formats())}
    kept: list[BrowseRecord] = []
    for record in records:
        book_format = (record.format or "").casefold()
        if book_format and book_format not in requested_formats:
            continue
        if not book_matches_requested_languages(record.language, requested_languages):
            continue
        md5 = md5_from_record_id(record.id)
        if md5 is None:
            continue
        kept.append(replace(record, id=f"{PROVIDER_ID}:{md5}", source="direct_download"))
    return kept


class LibgenProvider:
    """LibGen provider: searches the Libgen catalogue and downloads through ads.php."""

    id = PROVIDER_ID
    display_name = DISPLAY_NAME

    def __init__(self) -> None:
        self._last_search_type = "title_author"

    @property
    def last_search_type(self) -> str:
        return self._last_search_type

    def is_enabled(self) -> bool:
        # The same opt-in as the Libgen source: mirrors alone were only ever used to
        # download Anna's Archive results, so they must not start searches by themselves.
        return config.get("LIBGEN_SEARCH_ENABLED", False) is True and bool(_mirror_pool())

    def handles(self, url: str) -> bool:
        return _mirror_pool().owns(url)

    def search(
        self,
        book: BookMetadata,
        plan: ReleaseSearchPlan,
        *,
        expand_search: bool = False,
        content_type: str = "ebook",
    ) -> list[BrowseRecord]:
        """Search Libgen: the first query that finds anything wins."""
        del expand_search
        if content_type != "ebook":
            return []
        pool = _mirror_pool()
        if not pool:
            return []

        manual = plan.source_filters is not None or bool(plan.manual_query)
        self._last_search_type = "manual" if manual else "title_author"
        filters = plan.source_filters
        languages = filters.lang if filters is not None else plan.languages
        formats = filters.format if filters is not None else None
        max_results = coerce_positive_int(
            config.get("LIBGEN_SEARCH_MAX_RESULTS", DEFAULT_MAX_RESULTS), DEFAULT_MAX_RESULTS
        )

        for query in build_query_candidates(plan, book):
            logger.info("Searching LibGen for: %s", query)
            records = scraper.search_libgen(query, pool.ordered(), max_results=max_results)
            kept = _keep(records, languages, formats)
            if kept:
                return kept
        return []

    def download(
        self,
        book_info: BrowseRecord,
        book_path: Path,
        progress_callback: Callable[[float], None] | None,
        cancel_flag: Event | None,
        status_callback: Callable[[str, str | None], None] | None,
    ) -> str | None:
        """Download the file through each mirror's ads.php page in turn."""
        md5 = md5_from_record_id(book_info.id)
        if md5 is None:
            msg = f"LibGen record {book_info.id!r} does not name an MD5"
            raise RuntimeError(msg)
        return download_md5(
            md5,
            book_path,
            _mirror_pool().ordered(),
            size=book_info.size or "",
            progress_callback=progress_callback,
            cancel_flag=cancel_flag,
            status_callback=status_callback,
        )
