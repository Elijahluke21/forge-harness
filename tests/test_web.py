"""Web search and page reading: results, readable text, and refusing the home network."""

import httpx
import pytest

from conftest import FakeClient, text
from harness.app import build_forge
from harness.config import ForgeConfig
from harness.modes import ApprovalPolicy
from harness.tools import web

DDG_PAGE = """
<div class="result results_links"><div class="links_main">
  <a rel="nofollow" class="result__a" href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fwww.tnaqua.org%2Fvisit%2F&amp;rut=x">Tennessee <b>Aquarium</b> | Visit</a>
  <a class="result__snippet" href="#">Open daily 10 a.m. to 6 p.m.</a>
</div></div>
<div class="result"><a class="result__a" href="https://duckduckgo.com/y.js?ad_domain=x">An ad</a></div>
<div class="result"><a class="result__a" href="https://example.org/b">Second</a><a class="result__snippet">B snippet</a></div>
"""

ARTICLE = """<!doctype html><html><head><title>Hours &amp; tickets</title><style>.x{}</style>
<script>alert('no')</script></head><body><nav>Menu Home Shop</nav>
<main><h1>Hours</h1><p>Open   daily
from 10 to 6.</p><ul><li>Adults $40</li><li>Kids $30</li></ul>
<table><tr><td>Mon</td><td>10-6</td></tr></table></main><footer>Copyright</footer></body></html>"""


def public(host):
    async def resolve(h):
        return {"public.test": ["93.184.216.34"], "nas.test": ["192.168.1.20"], "orin.test": ["100.101.102.103"],
                "rebind.test": ["93.184.216.34", "10.0.0.5"]}.get(h, ["93.184.216.34"])
    return resolve


def _tools(handler, **kw):
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return web.WebTools(client=client, resolve=public(None), **kw)


def test_html_to_text_keeps_the_reading_and_drops_the_chrome():
    title, body = web.html_to_text(ARTICLE)
    assert title == "Hours & tickets"
    assert "# Hours" in body and "Open daily from 10 to 6." in body
    assert "- Adults $40" in body and "Mon" in body and "10-6" in body
    assert "alert" not in body and "Menu" not in body and "Copyright" not in body


def test_duckduckgo_results_skip_ads_and_unwrap_links():
    results = web.parse_duckduckgo(DDG_PAGE, 5)
    assert results == [
        {"title": "Tennessee Aquarium | Visit", "url": "https://www.tnaqua.org/visit/", "snippet": "Open daily 10 a.m. to 6 p.m."},
        {"title": "Second", "url": "https://example.org/b", "snippet": "B snippet"},
    ]
    assert "No results" in web.format_results("x", [])


@pytest.mark.parametrize("url", [
    "http://localhost:8787/api/sessions", "http://127.0.0.1/", "http://192.168.1.1/admin", "http://10.0.0.2",
    "http://100.100.100.100/", "https://blankenship-nas.tailb6e052.ts.net:5007/", "http://nas.test/",
    "http://orin.test:4000/v1/models", "http://rebind.test/", "http://[::1]/", "http://[::ffff:192.168.1.1]/",
    "file:///etc/passwd", "ftp://public.test/x", "http://169.254.169.254/latest/meta-data/",
])
async def test_home_network_and_odd_schemes_are_refused(url):
    with pytest.raises(web.WebError):
        await web.check_public(url, public(None))


async def test_public_addresses_pass():
    assert await web.check_public("https://public.test/a", public(None)) == "https://public.test/a"
    assert await web.check_public("https://93.184.216.34/", public(None))


async def test_fetch_reads_a_page_and_marks_it_as_someone_elses():
    def handle(req):
        return httpx.Response(200, headers={"content-type": "text/html; charset=utf-8"}, text=ARTICLE)
    out = await _tools(handle).fetch("public.test/hours")
    assert out.startswith(web.PAGE_NOTE)
    assert "Address: https://public.test/hours" in out and "Adults $40" in out


async def test_a_redirect_into_the_home_network_is_refused():
    def handle(req):
        if req.url.host == "public.test":
            return httpx.Response(302, headers={"location": "http://nas.test/settings"})
        raise AssertionError("must not reach the NAS")
    out = await _tools(handle).fetch("https://public.test/go")
    assert out.startswith("[error]") and "private network" in out


async def test_fetch_cuts_long_pages_and_refuses_binaries():
    def handle(req):
        if req.url.path == "/long":
            return httpx.Response(200, headers={"content-type": "text/plain"}, text="x" * 500)
        return httpx.Response(200, headers={"content-type": "application/pdf"}, content=b"%PDF-1.7")
    t = _tools(handle, max_chars=100)
    assert "cut at 100 characters" in await t.fetch("https://public.test/long")
    assert "can't read" in await t.fetch("https://public.test/doc.pdf")


async def test_search_through_duckduckgo_and_searxng():
    seen = []

    def handle(req):
        seen.append(req)
        if req.url.host == "html.duckduckgo.com":
            assert b"q=aquarium+hours" in req.content
            return httpx.Response(200, text=DDG_PAGE)
        assert req.url.params["format"] == "json"
        return httpx.Response(200, json={"results": [{"title": "S", "url": "https://s.test/", "content": "snip"}]})

    out = await _tools(handle).search("aquarium   hours", 1)
    assert "1. Tennessee Aquarium | Visit\n   https://www.tnaqua.org/visit/" in out and "Second" not in out
    out = await _tools(handle, backend="searxng", searxng_url="http://searx.lan:8080/").search("x")
    assert "https://s.test/" in out and str(seen[-1].url).startswith("http://searx.lan:8080/search")
    assert (await _tools(handle).search("  ")).startswith("[error]")


def test_bad_backend_settings():
    with pytest.raises(web.WebError):
        web.WebTools(backend="google")
    with pytest.raises(web.WebError, match="searxng_url"):
        web.WebTools(backend="searxng")


def test_web_tools_are_read_only_and_reach_workers(tmp_path):
    (tmp_path / "ws").mkdir()
    base = dict(sessions_dir=str(tmp_path / "s"), memory_path=str(tmp_path / "m.json"), workspace=str(tmp_path / "ws"))
    forge = build_forge(ForgeConfig(**base), client=FakeClient(lambda m, s, t: text("ok")))
    assert {"web_search", "web_fetch"} <= set(forge.orchestrator.registry.names())
    assert {"web_search", "web_fetch"} <= set(forge.worker_registry.names())
    assert ApprovalPolicy(mode="read").decide("web_fetch", {"url": "https://x"}).action == "allow"
    off = build_forge(ForgeConfig(**base, web_search_backend="off"), client=FakeClient(lambda m, s, t: text("ok")))
    assert "web_search" not in off.orchestrator.registry.names()
