"""Mirror failover for Direct Download sites that search by themselves.

A site such as OceanofPDF or Welib is reached through mirrors the user lists in Settings.
``MirrorPool`` tries them in the user's order, skips one that cannot be reached or that
answers with something other than the site, and starts later searches on the mirror that
answered last. A provider only says how to build its URLs and how to tell its own pages
apart; the failover and the error wording are shared.

Anna's Archive keeps its own selector (``network.AAMirrorSelector``): it also rotates DNS
and quarantines dead mirrors for every caller of ``html_get_page``.
"""

import threading
from dataclasses import dataclass
from typing import TYPE_CHECKING
from urllib.parse import urlparse

from shelfmark.core import search_deadline
from shelfmark.core.logger import setup_logger
from shelfmark.download import http as downloader
from shelfmark.download import network
from shelfmark.release_sources.direct_download.common import (
    DirectDownloadUnavailableError,
    html_response_text,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

logger = setup_logger(__name__)

# Source id -> the mirror that answered last, so the next search does not wait on a
# mirror that just failed. Process-wide: every search of a source shares its mirrors.
_last_good: dict[str, str] = {}
_last_good_lock = threading.Lock()


def _origin(url: str) -> tuple[str, str, int | None] | None:
    try:
        parsed = urlparse(url)
        hostname = (parsed.hostname or "").lower().rstrip(".")
        if not hostname:
            return None
        return parsed.scheme.lower(), hostname, parsed.port
    except ValueError:
        return None


@dataclass(frozen=True)
class MirrorPage:
    """A page one mirror answered with."""

    base_url: str
    url: str
    html: str


class MirrorPool:
    """The configured mirrors of one site, tried in order until one answers."""

    def __init__(self, source_id: str, display_name: str, base_urls: Sequence[str]) -> None:
        self.source_id = source_id
        self.display_name = display_name
        self.base_urls = list(dict.fromkeys(url.rstrip("/") for url in base_urls if url))

    def __bool__(self) -> bool:
        return bool(self.base_urls)

    def ordered(self) -> list[str]:
        """Mirrors in the user's order, with the one that answered last moved first."""
        with _last_good_lock:
            preferred = _last_good.get(self.source_id)
        if preferred not in self.base_urls:
            return list(self.base_urls)
        return [preferred, *(url for url in self.base_urls if url != preferred)]

    def base_for(self, url: str) -> str | None:
        """The configured mirror ``url`` belongs to: same scheme, host and port."""
        origin = _origin(url)
        if origin is None:
            return None
        return next((base for base in self.base_urls if _origin(base) == origin), None)

    def owns(self, url: str) -> bool:
        return self.base_for(url) is not None

    def fetch(
        self,
        path: str,
        *,
        check: Callable[[str], str | None] | None = None,
    ) -> MirrorPage:
        """Fetch ``path`` (with its query) from the first mirror that gives a usable page.

        ``check`` returns why a page is not usable (a challenge, a parked domain), or None.
        A mirror that fails moves the search on to the next one. When every mirror fails,
        the error names each of them and why, or is the single mirror's own reason.
        """
        if not self.base_urls:
            msg = f"No {self.display_name} mirror is configured."
            raise DirectDownloadUnavailableError(msg)

        failures: list[tuple[str, str]] = []
        for base_url in self.ordered():
            # Each mirror may need its own challenge solve; nobody waits for one past the
            # search budget.
            if search_deadline.expired():
                failures.append((base_url, search_deadline.deadline_message()))
                break

            selector = network.AAMirrorSelector()
            response = downloader.html_get_page(
                f"{base_url}{path}",
                selector=selector,
                allow_bypasser_fallback=True,
                include_response_url=True,
            )
            html = html_response_text(response)
            answered_url = response[1] if isinstance(response, tuple) else f"{base_url}{path}"
            if not html:
                detail = getattr(selector, "last_failure", None) or "The site could not be reached."
                failures.append((base_url, f"Unable to reach {self.display_name}. {detail}"))
                continue

            reason = check(html) if check else None
            if reason:
                failures.append((base_url, reason))
                continue

            with _last_good_lock:
                _last_good[self.source_id] = base_url
            return MirrorPage(base_url=base_url, url=answered_url or f"{base_url}{path}", html=html)

        for base_url, reason in failures:
            logger.warning("%s mirror %s failed: %s", self.display_name, base_url, reason)
        if len(failures) == 1:
            raise DirectDownloadUnavailableError(failures[0][1])
        listed = "; ".join(f"{urlparse(base).netloc}: {reason}" for base, reason in failures)
        msg = f"Every {self.display_name} mirror failed. {listed}"
        raise DirectDownloadUnavailableError(msg)


def reset_last_good() -> None:
    """Forget which mirrors answered last (for tests)."""
    with _last_good_lock:
        _last_good.clear()
