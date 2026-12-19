"""Mirror failover shared by the Direct Download sites that search by themselves."""

from types import SimpleNamespace

import pytest

from shelfmark.release_sources.direct_download import search_mirrors
from shelfmark.release_sources.direct_download.common import DirectDownloadUnavailableError
from shelfmark.release_sources.direct_download.search_mirrors import MirrorPool

FIRST = "https://first.example"
SECOND = "https://second.example"
PARKED = "<html><body>This domain is for sale</body></html>"
GOOD = "<html><body><div class='site'>results</div></body></html>"


def _not_the_site(html: str) -> str | None:
    return None if "class='site'" in html else "answered with a page that is not the site"


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    search_mirrors.reset_last_good()
    monkeypatch.setattr(
        search_mirrors.network, "AAMirrorSelector", lambda: SimpleNamespace(last_failure=None)
    )
    yield
    search_mirrors.reset_last_good()


def _serve(monkeypatch, pages: dict[str, str]) -> list[str]:
    requested: list[str] = []

    def fake_html_get_page(url, *_args, **_kwargs):
        requested.append(url)
        return pages.get(url, "")

    monkeypatch.setattr(search_mirrors.downloader, "html_get_page", fake_html_get_page)
    return requested


def test_the_first_mirror_that_answers_is_used(monkeypatch):
    requested = _serve(monkeypatch, {f"{FIRST}/search?q=x": GOOD})

    page = MirrorPool("site", "Site", [FIRST, SECOND]).fetch("/search?q=x", check=_not_the_site)

    assert page.base_url == FIRST
    assert requested == [f"{FIRST}/search?q=x"]


def test_an_unreachable_mirror_moves_on_to_the_next(monkeypatch):
    requested = _serve(monkeypatch, {f"{SECOND}/search?q=x": GOOD})

    page = MirrorPool("site", "Site", [FIRST, SECOND]).fetch("/search?q=x", check=_not_the_site)

    assert page.base_url == SECOND
    assert requested == [f"{FIRST}/search?q=x", f"{SECOND}/search?q=x"]


def test_a_parked_mirror_moves_on_to_the_next(monkeypatch):
    _serve(monkeypatch, {f"{FIRST}/s": PARKED, f"{SECOND}/s": GOOD})

    page = MirrorPool("site", "Site", [FIRST, SECOND]).fetch("/s", check=_not_the_site)

    assert page.base_url == SECOND


def test_the_mirror_that_answered_last_is_tried_first(monkeypatch):
    _serve(monkeypatch, {f"{SECOND}/s": GOOD})
    MirrorPool("site", "Site", [FIRST, SECOND]).fetch("/s")

    requested = _serve(monkeypatch, {f"{FIRST}/s": GOOD, f"{SECOND}/s": GOOD})
    MirrorPool("site", "Site", [FIRST, SECOND]).fetch("/s")

    assert requested == [f"{SECOND}/s"]


def test_the_last_good_mirror_is_remembered_per_site(monkeypatch):
    _serve(monkeypatch, {f"{SECOND}/s": GOOD})
    MirrorPool("one", "One", [FIRST, SECOND]).fetch("/s")

    assert MirrorPool("two", "Two", [FIRST, SECOND]).ordered() == [FIRST, SECOND]


def test_a_single_mirror_failing_keeps_its_own_reason(monkeypatch):
    _serve(monkeypatch, {f"{FIRST}/s": PARKED})

    with pytest.raises(DirectDownloadUnavailableError, match=r"^answered with a page"):
        MirrorPool("site", "Site", [FIRST]).fetch("/s", check=_not_the_site)


def test_every_mirror_failing_names_each_one(monkeypatch):
    _serve(monkeypatch, {f"{SECOND}/s": PARKED})

    with pytest.raises(DirectDownloadUnavailableError) as raised:
        MirrorPool("site", "Site", [FIRST, SECOND]).fetch("/s", check=_not_the_site)

    message = str(raised.value)
    assert message.startswith("Every Site mirror failed.")
    assert "first.example: Unable to reach Site." in message
    assert "second.example: answered with a page that is not the site" in message


def test_no_mirror_configured_is_an_error_not_an_empty_answer():
    with pytest.raises(DirectDownloadUnavailableError, match="No Site mirror"):
        MirrorPool("site", "Site", []).fetch("/s")


def test_a_spent_search_budget_stops_before_the_next_mirror(monkeypatch):
    requested = _serve(monkeypatch, {})
    monkeypatch.setattr(search_mirrors.search_deadline, "expired", lambda: True)

    with pytest.raises(DirectDownloadUnavailableError):
        MirrorPool("site", "Site", [FIRST, SECOND]).fetch("/s")

    assert requested == []


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        (f"{SECOND}/md5/abc", SECOND),
        ("https://SECOND.example./md5/abc", SECOND),
        ("http://second.example/md5/abc", None),
        ("https://second.example:8443/md5/abc", None),
        ("https://other.example/md5/abc", None),
        ("not a url", None),
    ],
)
def test_a_url_belongs_to_a_mirror_only_on_the_same_origin(url, expected):
    assert MirrorPool("site", "Site", [FIRST, SECOND]).base_for(url) == expected


def test_duplicate_and_trailing_slash_mirrors_collapse():
    assert MirrorPool("site", "Site", [f"{FIRST}/", FIRST, "", SECOND]).base_urls == [
        FIRST,
        SECOND,
    ]
