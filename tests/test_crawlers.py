import pytest

from mdcrawl.services import MarkdownService
from mdcrawl.storage import url_hash
from mdcrawl.tasks import TASKS, RecursiveCrawler, SitemapCrawler


async def test_recursive_crawl_stays_in_scope(site):
    result = await RecursiveCrawler(f"{site.base}/docs/").crawl()
    urls = {r["url"] for r in result["results"]}
    assert urls == {f"{site.base}/docs/", f"{site.base}/docs/a", f"{site.base}/docs/b"}
    assert all(r["status"] == "success" for r in result["results"])
    # each page is fetched once even though we need both Markdown and links
    assert site.hits["/docs/"] == 1


async def test_recursive_crawl_backward_links_and_max_pages(site):
    result = await RecursiveCrawler(
        f"{site.base}/docs/", allowed_backward_links=True, max_pages=10
    ).crawl()
    assert f"{site.base}/" in {r["url"] for r in result["results"]}
    assert "https://elsewhere.example/" not in {r["url"] for r in result["results"]}

    limited = await RecursiveCrawler(f"{site.base}/", max_pages=2).crawl()
    assert limited["pages_crawled"] == 2


async def test_sitemap_crawl_follows_index_and_caches_pages(site):
    result = await SitemapCrawler(site.base).crawl()
    assert result["sitemap_url"] == f"{site.base}/sitemap_index.xml"
    assert result["sitemaps_processed"] == 2
    by_url = {r["url"]: r for r in result["results"]}
    assert by_url[f"{site.base}/docs/a"]["status"] == "success"
    assert by_url[f"{site.base}/missing"]["status"] == "error"
    page = await MarkdownService.for_url(site.base).get_by_hash(url_hash(f"{site.base}/docs/a"))
    assert "Alpha" in page["content"]


def test_task_parameter_validation():
    spec = TASKS["structured_task"]
    for bad in ({}, {"prompt": "x", "nope": 1}, {"prompt": 3}):
        try:
            spec.validate(bad)
        except ValueError:
            continue
        raise AssertionError(f"accepted {bad}")
    assert spec.validate({"prompt": "x"}) == {"prompt": "x"}


@pytest.mark.parametrize("task_name", ["sitemap_crawl", "recursive_crawl"])
@pytest.mark.parametrize("parameter", ["max_pages", "concurrent_requests"])
@pytest.mark.parametrize("value", [0, -1, True, False])
def test_crawl_task_integer_parameters_must_be_positive_integers(task_name, parameter, value):
    with pytest.raises(ValueError, match=parameter):
        TASKS[task_name].validate({parameter: value})


@pytest.mark.parametrize("task_name", ["sitemap_crawl", "recursive_crawl"])
@pytest.mark.parametrize("parameter", ["max_pages", "concurrent_requests"])
def test_crawl_task_integer_parameters_accept_one(task_name, parameter):
    assert TASKS[task_name].validate({parameter: 1}) == {parameter: 1}


@pytest.mark.parametrize("site", ["pages", "index", "malformed"], indirect=True)
async def test_fallback_sitemap_is_downloaded_once(site):
    result = await SitemapCrawler(site.base).crawl()
    assert site.hits["/sitemap.xml"] == 1
    assert result["sitemap_url"] == f"{site.base}/sitemap.xml"
    if site.param_mode == "malformed":
        assert result["pages_processed"] == 0
        assert result["results"][0]["type"] == "sitemap"
        assert result["results"][0]["status"] == "error"
    else:
        assert result["pages_processed"] == 3
        assert result["sitemaps_processed"] == (2 if site.param_mode == "index" else 1)
        by_url = {r["url"]: r for r in result["results"]}
        assert by_url[f"{site.base}/docs/a"]["status"] == "success"
        assert by_url[f"{site.base}/missing"]["status"] == "error"
