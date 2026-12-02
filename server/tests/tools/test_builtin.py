import httpx
import pytest

from coreassistant.tools.builtin import files, register_all, web
from coreassistant.tools.hub import ToolHub
from coreassistant.tools.spec import ToolContext


@pytest.fixture
def hub():
    h = ToolHub()
    register_all(h)
    return h


@pytest.fixture
def ctx(tmp_path):
    return ToolContext(run_id="r", principal="secretary", workspace=tmp_path)


async def test_write_read_list_search(hub, ctx):
    res = await hub.invoke("files__write", {"path": "notes/План.md", "content": "Купить молоко\n"},
                           ctx)
    assert not res.is_error and "Создан" in res.content
    res = await hub.invoke("files__append", {"path": "notes/План.md", "content": "Позвонить\n"},
                           ctx)
    assert not res.is_error
    res = await hub.invoke("files__read", {"path": "notes/План.md"}, ctx)
    assert "Купить молоко" in res.content and "Позвонить" in res.content
    res = await hub.invoke("files__list", {"recursive": True}, ctx)
    assert "План.md" in res.content
    res = await hub.invoke("files__search", {"query": "молок"}, ctx)
    assert "notes/План.md:1:" in res.content


@pytest.mark.parametrize("path", ["../outside.txt", "..\\outside.txt", "/etc/passwd",
                                  "C:/Windows/win.ini", "a/../../x"])
async def test_path_escape_is_refused(hub, ctx, path):
    res = await hub.invoke("files__read", {"path": path}, ctx)
    assert res.is_error
    res = await hub.invoke("files__write", {"path": path, "content": "x"}, ctx)
    assert res.is_error
    assert not (ctx.workspace.parent / "outside.txt").exists()


def test_resolve_safe_root(tmp_path):
    assert files.resolve_safe(tmp_path, ".") == str(tmp_path.resolve())


@pytest.mark.parametrize("query", ["погода в Казани, завтра", "что такое MCP?",
                                   "курс USD+EUR", "«Война и мир» читать"])
def test_query_with_punctuation_is_accepted(query):
    # Donor bug: these returned [] silently.
    assert web.normalize_query(query) == query


def test_query_normalization_limits():
    assert web.normalize_query("  a\n\tb  ") == "a b"
    assert web.normalize_query("") is None
    assert web.normalize_query("x" * 301) is None


@pytest.mark.parametrize("url", ["http://127.0.0.1:5432/", "http://localhost/",
                                 "http://10.0.0.5/", "http://192.168.1.10:8123/api",
                                 "http://169.254.169.254/latest/meta-data", "http://[::1]/",
                                 "file:///etc/passwd", "ftp://example.org/"])
async def test_ssrf_guard_blocks_internal(url):
    with pytest.raises(web.BlockedAddress):
        await web.assert_public_url(url)


async def test_fetch_extracts_text_and_follows_redirects(monkeypatch):
    def handler(request: httpx.Request):
        if request.url.path == "/old":
            return httpx.Response(302, headers={"location": "/new"})
        return httpx.Response(200, headers={"content-type": "text/html; charset=utf-8"},
                              text="<html><head><title>T</title><script>x()</script></head>"
                                   "<body><nav>menu</nav><p>Привет, мир</p></body></html>")

    monkeypatch.setattr(web, "transport", httpx.MockTransport(handler))
    final, text = await web.fetch_text("https://site.test/old", check_address=False)
    assert final == "https://site.test/new"
    assert "Привет, мир" in text and "x()" not in text and "menu" not in text


async def test_fetch_rechecks_address_after_redirect(monkeypatch):
    checked = []

    async def fake_check(url):
        checked.append(url)
        if "127.0.0.1" in url:
            raise web.BlockedAddress("internal")

    def handler(request):
        return httpx.Response(302, headers={"location": "http://127.0.0.1:8123/"})

    monkeypatch.setattr(web, "assert_public_url", fake_check)
    monkeypatch.setattr(web, "transport", httpx.MockTransport(handler))
    with pytest.raises(web.BlockedAddress):
        await web.fetch_text("https://site.test/")
    assert checked == ["https://site.test/", "http://127.0.0.1:8123/"]


async def test_search_survives_tls_error_and_falls_through(monkeypatch):
    import ssl

    calls = []

    async def broken(q, limit):
        calls.append("ddg")
        raise ssl.SSLError("DECRYPTION_FAILED_OR_BAD_RECORD_MAC")

    async def ok(q, limit):
        calls.append("bing")
        return [{"title": "Погода в Казани", "url": "https://x.test", "description": ""}]

    monkeypatch.setitem(web._ENGINES, "duckduckgo", broken)
    monkeypatch.setitem(web._ENGINES, "bing", ok)
    res = await web.search_web("погода в Казани")
    assert res and res[0]["url"] == "https://x.test"
    assert calls == ["ddg", "ddg", "bing"]  # one retry, then the next engine


async def test_web_results_are_untrusted(hub, ctx, monkeypatch):
    async def fake_search(q, limit, engine):
        return [{"title": "Погода", "url": "https://x.test", "description": "d"}]

    monkeypatch.setattr(web, "search_web", fake_search)
    res = await hub.invoke("web__search", {"query": "погода, завтра?"}, ctx)
    assert res.untrusted and "https://x.test" in res.content
