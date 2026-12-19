"""Links to searches Shelfmark cannot run itself, shown next to Direct Download results.

Welib asks new visitors to prove they are human (hCaptcha) before it shows results, so
Shelfmark does not search it. A person can, so the release list links to the same
search on Welib, where the user downloads the file by hand.
"""

from typing import TYPE_CHECKING
from urllib.parse import quote_plus

from shelfmark.core import mirrors
from shelfmark.core.config import config
from shelfmark.release_sources.libgen.source import build_query_candidates

if TYPE_CHECKING:
    from shelfmark.core.search_plan import ReleaseSearchPlan
    from shelfmark.metadata_providers import BookMetadata


def _welib_switched_on() -> bool:
    """Whether Welib's toggle in Download Sources -> Slow downloads is on."""
    entries = config.get("SOURCE_PRIORITY")
    if isinstance(entries, list):
        for entry in entries:
            if isinstance(entry, dict) and entry.get("id") == "welib":
                return bool(entry.get("enabled", True))
    from shelfmark.config.env import _LEGACY_ALLOW_USE_WELIB

    return _LEGACY_ALLOW_USE_WELIB


def search_links(book: BookMetadata, plan: ReleaseSearchPlan) -> list[dict[str, str]]:
    """``{"name", "url"}`` pairs for searches the user can open in their browser."""
    welib = mirrors.get_welib_mirrors()
    if not welib or not _welib_switched_on():
        return []
    queries = build_query_candidates(plan, book)
    if not queries:
        return []
    return [{"name": "Welib", "url": f"{welib[0]}/search?q={quote_plus(queries[0])}"}]
