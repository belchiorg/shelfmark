"""Direct Download's LibGen provider: enablement, filtering, routing and download."""

from types import SimpleNamespace

import pytest

from shelfmark.core import mirrors
from shelfmark.core.models import SearchFilters
from shelfmark.core.search_plan import ReleaseSearchPlan, ReleaseSearchVariant
from shelfmark.release_sources import BrowseRecord
from shelfmark.release_sources.direct_download import libgen as lg
from shelfmark.release_sources.direct_download import registry, search_mirrors

BASE = "https://libgen.example"
BACKUP = "https://backup-libgen.example"
DUNE = "862fb247a213f0b29ecb118d87db06ae"
MESSIAH = "6e3dc356bf4a19c436ccc5a15ec0090e"
FRENCH = "868b73532ff6e32c53e5ac03956d03ef"


def _record(md5, *, fmt="epub", language="en", title="Dune"):
    return BrowseRecord(
        id=md5,
        title=title,
        source="libgen",
        author="Frank Herbert",
        language=language,
        size="1 MB",
        format=fmt,
        source_url=f"{BASE}/ads.php?md5={md5}",
    )


CATALOGUE = [
    _record(DUNE),
    _record(MESSIAH, fmt="cbz", title="Dune Messiah"),
    _record(FRENCH, language="fr", title="Dune (French)"),
]


def _plan(*, manual_query=None, source_filters=None, languages=None):
    variant = ReleaseSearchVariant(title="Dune", author="Frank Herbert", languages=None)
    return ReleaseSearchPlan(
        languages=languages if languages is not None else ["en"],
        isbn_candidates=[],
        author="Frank Herbert",
        title_variants=[variant],
        grouped_title_variants=[variant],
        manual_query=manual_query,
        source_filters=source_filters,
    )


@pytest.fixture
def configured(monkeypatch):
    """LibGen search switched on with two mirrors, and every request kept off the network."""
    settings = {"LIBGEN_SEARCH_ENABLED": True, "DIRECT_DOWNLOAD_ENABLED": True}
    search_mirrors.reset_last_good()
    getter = SimpleNamespace(get=lambda key, default=None: settings.get(key, default))
    monkeypatch.setattr(lg, "config", getter)
    monkeypatch.setattr(registry, "config", getter)
    monkeypatch.setattr(mirrors, "_get_config", lambda: {"LIBGEN_MIRROR_URLS": [BASE, BACKUP]})
    monkeypatch.setattr(lg, "get_supported_formats", lambda: ["epub", "mobi"])
    queries: list[tuple[str, list[str]]] = []

    def search_libgen(query, mirror_list, *, max_results):
        queries.append((query, list(mirror_list)))
        return list(CATALOGUE)

    monkeypatch.setattr(lg.scraper, "search_libgen", search_libgen)
    return SimpleNamespace(settings=settings, queries=queries)


# --- Search ---


def test_search_keeps_supported_formats_in_requested_languages(configured):
    records = lg.LibgenProvider().search(SimpleNamespace(title="Dune"), _plan())

    assert [record.id for record in records] == [f"libgen:{DUNE}"]
    assert records[0].source == "direct_download"
    assert configured.queries[0] == ("Dune Frank Herbert", [BASE, BACKUP])


def test_search_without_a_language_preference_keeps_every_language(configured):
    records = lg.LibgenProvider().search(SimpleNamespace(title="Dune"), _plan(languages=[]))

    assert [record.id for record in records] == [f"libgen:{DUNE}", f"libgen:{FRENCH}"]


def test_manual_search_uses_its_own_filters(configured):
    provider = lg.LibgenProvider()
    filters = SearchFilters(lang=["fr"], format=["epub"])

    records = provider.search(
        SimpleNamespace(title="Dune"),
        _plan(manual_query="dune herbert", source_filters=filters),
    )

    assert [record.id for record in records] == [f"libgen:{FRENCH}"]
    assert configured.queries[0][0] == "dune herbert"
    assert provider.last_search_type == "manual"


def test_audiobook_searches_are_not_sent_to_libgen(configured):
    records = lg.LibgenProvider().search(
        SimpleNamespace(title="Dune"), _plan(), content_type="audiobook"
    )

    assert records == []
    assert configured.queries == []


# --- Enablement and routing ---


def test_provider_needs_the_libgen_search_switch(configured):
    assert lg.LibgenProvider().is_enabled()

    configured.settings["LIBGEN_SEARCH_ENABLED"] = False

    assert not lg.LibgenProvider().is_enabled()


def test_provider_needs_a_mirror(configured, monkeypatch):
    monkeypatch.setattr(mirrors, "_get_config", lambda: {})

    assert not lg.LibgenProvider().is_enabled()


def test_direct_download_searches_libgen_when_it_is_the_only_site(configured):
    providers = registry.enabled_providers(registry.create_providers())

    assert [provider.id for provider in providers] == ["libgen"]


def test_libgen_records_are_routed_back_to_libgen(configured):
    assert registry.provider_for_record_id(f"libgen:{DUNE}").id == "libgen"
    assert lg.LibgenProvider().handles(f"{BACKUP}/ads.php?md5={DUNE}")
    assert not lg.LibgenProvider().handles(f"https://elsewhere.example/ads.php?md5={DUNE}")


# --- Download ---


def test_download_goes_through_the_shared_libgen_download(configured, monkeypatch, tmp_path):
    calls = []

    def download_md5(md5, book_path, mirror_urls, **kwargs):
        calls.append((md5, list(mirror_urls), kwargs["size"]))
        return str(book_path)

    monkeypatch.setattr(lg, "download_md5", download_md5)
    record = _record(DUNE)
    record.id = f"libgen:{DUNE}"
    path = tmp_path / "dune.epub"

    assert lg.LibgenProvider().download(record, path, None, None, None) == str(path)
    assert calls == [(DUNE, [BASE, BACKUP], "1 MB")]


def test_download_rejects_a_record_without_an_md5(configured, tmp_path):
    record = _record("not-an-md5")

    with pytest.raises(RuntimeError, match="does not name an MD5"):
        lg.LibgenProvider().download(record, tmp_path / "x.epub", None, None, None)
