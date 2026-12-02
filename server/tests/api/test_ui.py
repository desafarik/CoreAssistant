def test_ui_is_served_with_strict_csp(client):
    del client.headers["Authorization"]  # the page itself needs no token
    resp = client.get("/ui/")
    assert resp.status_code == 200 and "text/html" in resp.headers["content-type"]
    assert '<script src="/ui/app.js">' in resp.text
    csp = resp.headers["content-security-policy"]
    assert "script-src 'self'" in csp and "unsafe-inline" not in csp
    assert "frame-ancestors 'none'" in csp
    for path, ctype in (("/ui/app.js", "javascript"), ("/ui/app.css", "text/css")):
        r = client.get(path)
        assert r.status_code == 200 and ctype in r.headers["content-type"]


def test_root_redirects_to_ui(client):
    resp = client.get("/", follow_redirects=False)
    assert resp.status_code in (302, 307) and resp.headers["location"] == "/ui/"


def test_ui_has_no_inline_handlers_or_styles(client):
    # The CSP would silently block them in the browser.
    html = client.get("/ui/").text
    js = client.get("/ui/app.js").text
    assert " onclick=" not in html and " style=" not in html and "<script>" not in html
    assert 'style: `' not in js and "style: \"" not in js
