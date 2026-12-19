"""Links to searches the user opens themselves (Welib asks visitors for a captcha)."""

from types import SimpleNamespace

import pytest

from shelfmark.core import mirrors
from shelfmark.release_sources.direct_download import search_links as sl


def _plan(manual_query=None):
    variant = SimpleNamespace(title="Dune Messiah", author="Frank Herbert")
    return SimpleNamespace(manual_query=manual_query, title_variants=[variant], author="")


@pytest.fixture
def welib(monkeypatch):
    settings = {"SOURCE_PRIORITY": [{"id": "welib", "enabled": True}]}
    monkeypatch.setattr(
        sl, "config", SimpleNamespace(get=lambda key, default=None: settings.get(key, default))
    )
    monkeypatch.setattr(
        mirrors, "_get_config", lambda: {"WELIB_MIRROR_URLS": ["https://welib.example/"]}
    )
    return settings


def test_links_to_the_same_search_on_the_first_welib_mirror(welib):
    links = sl.search_links(SimpleNamespace(title="Dune Messiah"), _plan())

    assert links == [
        {"name": "Welib", "url": "https://welib.example/search?q=Dune+Messiah+Frank+Herbert"}
    ]


def test_a_manual_search_links_its_own_query(welib):
    links = sl.search_links(SimpleNamespace(title="x"), _plan(manual_query="dune & co"))

    assert links[0]["url"] == "https://welib.example/search?q=dune+%26+co"


def test_no_link_when_welib_is_switched_off(welib):
    welib["SOURCE_PRIORITY"] = [{"id": "welib", "enabled": False}]

    assert sl.search_links(SimpleNamespace(title="Dune"), _plan()) == []


def test_no_link_without_a_welib_mirror(welib, monkeypatch):
    monkeypatch.setattr(mirrors, "_get_config", lambda: {})

    assert sl.search_links(SimpleNamespace(title="Dune"), _plan()) == []
