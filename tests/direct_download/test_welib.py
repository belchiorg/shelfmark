"""Welib searches by itself, on every configured mirror, and downloads by MD5."""

from pathlib import Path
from threading import Event
from types import SimpleNamespace

import pytest

from shelfmark.core import mirrors
from shelfmark.core.models import SearchFilters
from shelfmark.release_sources import BrowseRecord
from shelfmark.release_sources.direct_download import annas_archive, registry, search_mirrors
from shelfmark.release_sources.direct_download import welib as wl
from shelfmark.release_sources.direct_download.common import DirectDownloadUnavailableError

BASE = "https://welib.example"
BACKUP = "https://backup-welib.example"
SEARCH_PAGE = (Path(__file__).parent / "fixtures" / "welib_search.html").read_text(encoding="utf-8")
EMPTY_SEARCH_PAGE = (
    '<html><body><form><input id="header-search-q" name="q"></form>'
    '<div class="book-list"></div></body></html>'
)
CHALLENGE_PAGE = (
    "<html><head><title>Just a moment...</title></head><body>"
    '<div id="challenge-form"></div><script src="/cdn-cgi/challenge-platform/x.js"></script>'
    "</body></html>"
)
# Welib's own verification page keeps the site header, search box included.
CAPTCHA_PAGE = (
    '<html><body><input id="header-search-q" name="q">'
    '<script src="https://js.hcaptcha.com/1/api.js" async defer></script></body></html>'
)
PARKED_PAGE = "<html><body>This domain may be for sale</body></html>"
CHILDREN_OF_DUNE = "6e3dc356bf4a19c436ccc5a15ec0090e"
GOD_EMPEROR = "868b73532ff6e32c53e5ac03956d03ef"


@pytest.fixture
def configured(monkeypatch):
    """Configure Welib mirrors and keep every request off the network."""
    settings = {
        "USE_CF_BYPASS": True,
        "SOURCE_PRIORITY": [{"id": "welib", "enabled": True}],
    }
    search_mirrors.reset_last_good()
    monkeypatch.setattr(
        wl, "config", SimpleNamespace(get=lambda key, default=None: settings.get(key, default))
    )
    monkeypatch.setattr(mirrors, "_get_config", lambda: {"WELIB_MIRROR_URLS": [BASE, BACKUP]})
    monkeypatch.setattr(
        search_mirrors.network, "AAMirrorSelector", lambda: SimpleNamespace(last_failure=None)
    )
    yield settings
    search_mirrors.reset_last_good()


def _serve(monkeypatch, pages: dict[str, str]) -> list[str]:
    requested: list[str] = []

    def fake_html_get_page(url, *_args, **_kwargs):
        requested.append(url)
        return pages.get(url, "")

    monkeypatch.setattr(search_mirrors.downloader, "html_get_page", fake_html_get_page)
    return requested


def _plan(**overrides):
    values = {
        "manual_query": None,
        "source_filters": None,
        "languages": None,
        "author": "Frank Herbert",
        "isbn_candidates": [],
        "grouped_title_variants": [SimpleNamespace(title="Dune", languages=None)],
    }
    values.update(overrides)
    return SimpleNamespace(**values)


# --- Parsing (fixture trimmed from a real Welib search page) ---


def test_every_book_card_becomes_one_record():
    records = wl.parse_search_results(SEARCH_PAGE, None, BASE)

    assert len(records) == 6
    first = records[0]
    assert first.id == f"welib:{CHILDREN_OF_DUNE}"
    assert first.title == "Children of Dune (The Dune Chronicles)"
    assert first.author == "Herbert, Frank; Herbert, Brian"
    assert first.format == "epub"
    assert first.language == "en"
    assert first.year == "2008"
    assert first.size == "0.4 MB"
    assert first.source_url == f"{BASE}/md5/{CHILDREN_OF_DUNE}"
    assert first.preview == f"{BASE}/proxy?cover=0"


def test_the_format_is_the_files_own_not_a_conversion_target():
    # The card reads "mobi · PDF": PDF is a conversion Welib offers, not this file.
    records = {r.id: r for r in wl.parse_search_results(SEARCH_PAGE, None, BASE)}

    assert records[f"welib:{GOD_EMPEROR}"].format == "mobi"


def test_a_card_without_a_year_still_parses():
    records = wl.parse_search_results(SEARCH_PAGE, None, BASE)

    no_year = [r for r in records if r.year is None]
    assert no_year
    assert all(r.size and r.language for r in no_year)


def test_language_and_format_filters_apply_locally():
    records = wl.parse_search_results(SEARCH_PAGE, SearchFilters(format=["pdf"], lang=["fr"]), BASE)

    assert [(r.format, r.language) for r in records] == [("pdf", "fr")]


def test_unfiltered_search_keeps_only_the_supported_formats():
    # The fixture's one PDF is not among the default supported formats.
    records = wl.parse_search_results(SEARCH_PAGE, SearchFilters(), BASE)

    assert len(records) == 5
    assert "pdf" not in {r.format for r in records}


def test_an_empty_search_page_parses_to_no_records():
    assert wl.parse_search_results(EMPTY_SEARCH_PAGE, None, BASE) == []


@pytest.mark.parametrize(
    ("record_id", "expected"),
    [
        (f"welib:{GOD_EMPEROR}", GOD_EMPEROR),
        (f"welib:{GOD_EMPEROR.upper()}", GOD_EMPEROR),
        (GOD_EMPEROR, GOD_EMPEROR),
        ("welib:not-an-md5", None),
        (f"oceanofpdf:{GOD_EMPEROR}", None),
    ],
)
def test_md5_is_read_from_the_record_id(record_id, expected):
    assert wl.md5_from_record_id(record_id) == expected


# --- Search ---


def test_title_and_author_are_searched(configured, monkeypatch):
    requested = _serve(monkeypatch, {f"{BASE}/search?q=Dune+Frank+Herbert": SEARCH_PAGE})
    provider = wl.WelibProvider()

    records = provider.search(SimpleNamespace(), _plan())

    assert requested == [f"{BASE}/search?q=Dune+Frank+Herbert"]
    assert len(records) == 5
    assert provider.last_search_type == "title_author"


def test_an_isbn_hit_is_returned_without_a_title_search(configured, monkeypatch):
    requested = _serve(monkeypatch, {f"{BASE}/search?q=9780441172719": SEARCH_PAGE})
    provider = wl.WelibProvider()

    records = provider.search(SimpleNamespace(), _plan(isbn_candidates=["9780441172719"]))

    assert requested == [f"{BASE}/search?q=9780441172719"]
    assert records
    assert provider.last_search_type == "isbn"


def test_an_isbn_miss_falls_back_to_title_and_author(configured, monkeypatch):
    requested = _serve(
        monkeypatch,
        {
            f"{BASE}/search?q=9780441172719": EMPTY_SEARCH_PAGE,
            f"{BASE}/search?q=Dune+Frank+Herbert": SEARCH_PAGE,
        },
    )

    records = wl.WelibProvider().search(SimpleNamespace(), _plan(isbn_candidates=["9780441172719"]))

    assert requested == [f"{BASE}/search?q=9780441172719", f"{BASE}/search?q=Dune+Frank+Herbert"]
    assert records


def test_title_variants_are_merged_without_duplicates(configured, monkeypatch):
    _serve(
        monkeypatch,
        {
            f"{BASE}/search?q=Dune+Frank+Herbert": SEARCH_PAGE,
            f"{BASE}/search?q=Duna+Frank+Herbert": SEARCH_PAGE,
        },
    )
    plan = _plan(
        grouped_title_variants=[
            SimpleNamespace(title="Dune", languages=None),
            SimpleNamespace(title="Duna", languages=["es"]),
        ]
    )

    records = wl.WelibProvider().search(SimpleNamespace(), plan)

    assert len(records) == len({r.id for r in records}) == 5


def test_manual_search_sends_the_query_as_typed(configured, monkeypatch):
    requested = _serve(monkeypatch, {f"{BASE}/search?q=god+emperor": SEARCH_PAGE})
    provider = wl.WelibProvider()

    provider.search(
        SimpleNamespace(), _plan(manual_query="god emperor", source_filters=SearchFilters())
    )

    assert requested == [f"{BASE}/search?q=god+emperor"]
    assert provider.last_search_type == "manual"


def test_a_challenged_mirror_falls_back_to_the_next(configured, monkeypatch):
    _serve(
        monkeypatch,
        {
            f"{BASE}/search?q=Dune+Frank+Herbert": CHALLENGE_PAGE,
            f"{BACKUP}/search?q=Dune+Frank+Herbert": SEARCH_PAGE,
        },
    )

    records = wl.WelibProvider().search(SimpleNamespace(), _plan())

    assert records[0].source_url == f"{BACKUP}/md5/{CHILDREN_OF_DUNE}"


def test_every_mirror_failing_is_reported_not_treated_as_no_results(configured, monkeypatch):
    _serve(
        monkeypatch,
        {
            f"{BASE}/search?q=Dune+Frank+Herbert": CHALLENGE_PAGE,
            f"{BACKUP}/search?q=Dune+Frank+Herbert": PARKED_PAGE,
        },
    )

    with pytest.raises(DirectDownloadUnavailableError) as raised:
        wl.WelibProvider().search(SimpleNamespace(), _plan())

    message = str(raised.value)
    assert "welib.example: Welib answered with a protection challenge" in message
    assert "backup-welib.example: Welib answered with a page that is not a Welib page" in message


def test_a_captcha_page_is_reported_not_treated_as_no_results(configured, monkeypatch):
    path = "/search?q=Dune+Frank+Herbert"
    _serve(monkeypatch, {f"{BASE}{path}": CAPTCHA_PAGE, f"{BACKUP}{path}": CAPTCHA_PAGE})

    with pytest.raises(DirectDownloadUnavailableError, match="human verification"):
        wl.WelibProvider().search(SimpleNamespace(), _plan())


def test_a_captcha_mirror_falls_back_to_the_next(configured, monkeypatch):
    path = "/search?q=Dune+Frank+Herbert"
    _serve(monkeypatch, {f"{BASE}{path}": CAPTCHA_PAGE, f"{BACKUP}{path}": SEARCH_PAGE})

    records = wl.WelibProvider().search(SimpleNamespace(), _plan())

    assert records[0].source_url == f"{BACKUP}/md5/{CHILDREN_OF_DUNE}"


def test_search_without_a_mirror_returns_nothing(configured, monkeypatch):
    monkeypatch.setattr(mirrors, "_get_config", lambda: {})

    assert wl.WelibProvider().search(SimpleNamespace(), _plan()) == []


# --- Enablement and routing ---


def test_provider_is_enabled_with_a_mirror_the_bypass_and_its_toggle(configured):
    assert wl.WelibProvider().is_enabled()


def test_toggle_off_disables_the_provider(configured):
    configured["SOURCE_PRIORITY"] = [{"id": "welib", "enabled": False}]

    assert not wl.WelibProvider().is_enabled()


def test_provider_is_off_without_the_cloudflare_bypass(configured):
    configured["USE_CF_BYPASS"] = False

    assert not wl.WelibProvider().is_enabled()


def test_nothing_saved_falls_back_to_the_legacy_default(configured, monkeypatch):
    configured.pop("SOURCE_PRIORITY")
    monkeypatch.setattr("shelfmark.config.env._LEGACY_ALLOW_USE_WELIB", False)

    assert not wl.WelibProvider().is_enabled()


def test_welib_records_route_to_the_welib_provider(configured):
    record = BrowseRecord(id=f"welib:{GOD_EMPEROR}", title="Dune", source="direct_download")

    provider = registry.provider_for_record(record)

    assert provider is not None
    assert provider.id == "welib"


def test_provider_handles_every_configured_mirror_only(configured):
    provider = wl.WelibProvider()

    assert provider.handles(f"{BASE}/md5/{GOD_EMPEROR}")
    assert provider.handles(f"{BACKUP}/md5/{GOD_EMPEROR}")
    assert not provider.handles(f"https://annas-archive.example/md5/{GOD_EMPEROR}")


def test_direct_download_is_available_with_only_welib(configured, monkeypatch):
    monkeypatch.setattr(
        registry.config,
        "get",
        lambda key, default=None: True if key == "DIRECT_DOWNLOAD_ENABLED" else default,
    )

    assert registry.get_unavailable_reason() is None
    assert [p.id for p in registry.enabled_providers()] == ["welib"]


# --- Download ---


def _record() -> BrowseRecord:
    return BrowseRecord(
        id=f"welib:{GOD_EMPEROR}",
        title="God Emperor of Dune",
        source="direct_download",
        format="mobi",
        size="1.2 MB",
    )


def test_download_goes_through_the_slow_download_page(configured, monkeypatch, tmp_path):
    attempts: list[str] = []

    def fake_try(url, source_id, book_info, book_path, *_args):
        attempts.append(url)
        assert source_id == "welib"
        return "https://partner.example/file.mobi"

    monkeypatch.setattr(annas_archive, "try_download_url", fake_try)

    result = wl.WelibProvider().download(_record(), tmp_path / "x.mobi", None, Event(), None)

    assert result == "https://partner.example/file.mobi"
    assert attempts == [f"{BASE}/slow_download/{GOD_EMPEROR}/0/0"]


def test_download_falls_back_to_the_next_mirror(configured, monkeypatch, tmp_path):
    attempts: list[str] = []

    def fake_try(url, *_args):
        attempts.append(url)
        return "https://partner.example/file.mobi" if url.startswith(BACKUP) else None

    monkeypatch.setattr(annas_archive, "try_download_url", fake_try)

    result = wl.WelibProvider().download(_record(), tmp_path / "x.mobi", None, Event(), None)

    assert result == "https://partner.example/file.mobi"
    assert attempts == [
        f"{BASE}/slow_download/{GOD_EMPEROR}/0/0",
        f"{BACKUP}/slow_download/{GOD_EMPEROR}/0/0",
    ]


def test_download_refuses_a_record_without_an_md5(configured, tmp_path):
    record = BrowseRecord(id="welib:../../etc", title="x", source="direct_download")

    with pytest.raises(RuntimeError, match="does not name an MD5"):
        wl.WelibProvider().download(record, tmp_path / "x", None, Event(), None)


def test_download_refuses_when_switched_off(configured, tmp_path):
    configured["SOURCE_PRIORITY"] = [{"id": "welib", "enabled": False}]

    with pytest.raises(RuntimeError, match="not enabled"):
        wl.WelibProvider().download(_record(), tmp_path / "x", None, Event(), None)


def test_cancelled_download_tries_nothing(configured, monkeypatch, tmp_path):
    attempts: list[str] = []
    monkeypatch.setattr(annas_archive, "try_download_url", lambda url, *_a: attempts.append(url))
    cancel = Event()
    cancel.set()

    assert wl.WelibProvider().download(_record(), tmp_path / "x", None, cancel, None) is None
    assert attempts == []
