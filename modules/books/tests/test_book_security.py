"""! @file
@brief Hostile books: links and pictures the sanitizer drops, SVGs and HTML files served
sandboxed, and the policy of the reader's frame."""
import io
import os
import zipfile

import pytest

from modules.books import book_index as bi

SVG = b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>'


@pytest.mark.parametrize("url", [
    "javascript:alert(1)", "java&#x09;script:alert(1)", "java&#10;script:alert(1)",
    "java&Tab;script:alert(1)", "&#1;javascript:alert(1)", " JaVaScRiPt:alert(1)",
    "javascript&colon;alert(1)", "vbscript:x", "file:///etc/passwd", "data:text/html,x",
    "blob:http://t/1", "//evil.example/x", "/api/auth/logout", "chapter2.xhtml#n1"])
def test_unsafe_links_are_dropped(url):
    assert bi.sanitize_html(f'<a href="{url}">x</a>') == "<a>x</a>"


def test_safe_links_and_pictures_are_kept():
    assert bi.sanitize_html('<a href="#n1">1</a>') == '<a href="#n1">1</a>'
    web = bi.sanitize_html('<a href="https://example.org/?a=1&amp;b=2">x</a>')
    assert 'href="https://example.org/?a=1&amp;b=2"' in web
    assert 'target="_blank" rel="noopener noreferrer"' in web
    assert bi.sanitize_html(web) == web
    for src in (bi.EPUB_ASSET + "OEBPS/a%20b.png", "data:image/png;base64,AA=="):
        assert bi.sanitize_html(f'<img src="{src}">') == f'<img src="{src}">'


@pytest.mark.parametrize("src", ["https://evil.example/pixel.gif", "/api/auth/logout", "fig.png", "data:text/html,x"])
def test_other_pictures_are_dropped(src):
    assert bi.sanitize_html(f'<p>a<img src="{src}" onerror="alert(1)">b</p>') == "<p>ab</p>"


def _epub():
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w") as z:
        z.writestr("mimetype", "application/epub+zip")
        z.writestr("page.xhtml", "<html><body><h1>One</h1><p>" + "Real words here. " * 40
                   + '</p><img src="fig.svg"/></body></html>')
        z.writestr("fig.svg", SVG)
    return b.getvalue()


def test_epub_svg_is_served_sandboxed(client, upload):
    rel = upload._post({"file": (io.BytesIO(_epub()), "evil_svg.epub"), "mode": "sync", "folder": ""},
                       "evil_svg.epub")["filename"]
    r = client.get(f"/api/books/asset/{rel}?name=fig.svg")
    assert r.status_code == 200 and r.data == SVG and r.mimetype == "image/svg+xml"
    csp = r.headers["Content-Security-Policy"]
    assert "default-src 'none'" in csp and "sandbox" in csp and "allow-scripts" not in csp
    assert r.headers["X-Content-Type-Options"] == "nosniff"


@pytest.mark.parametrize("name", ["evil.html", "evil.htm", "evil.fb2"])
def test_stored_html_opened_directly_is_sandboxed(client, app, name):
    fp = os.path.join(app.MEDIA_DIR, name)
    with open(fp, "wb") as f:
        f.write(b"<html><script>alert(1)</script></html>")
    try:
        with client.get("/api/file/" + name) as r:
            assert r.status_code == 200
            assert "sandbox" in r.headers.get("Content-Security-Policy", ""), r.headers
    finally:
        os.remove(fp)


def test_section_stored_before_the_rules_is_cleaned(client, host):
    db = host.db()
    db.execute("INSERT INTO book_sections (rel_path, idx, title, html, chars) VALUES (?,?,?,?,?)",
               ("old.html", 0, "", '<a href="java\tscript:alert(1)">x</a>', 1))
    db.commit()
    try:
        r = client.get("/api/books/section/old.html?idx=0").get_json()
        assert r["success"] and r["html"] == "<a>x</a>"
    finally:
        db.execute("DELETE FROM book_sections WHERE rel_path='old.html'")
        db.commit()


def test_reader_frame_policy(client):
    r = client.get("/api/books/frame")
    csp = r.headers["Content-Security-Policy"]
    assert r.status_code == 200 and b'id="reader_content"' in r.data
    assert "default-src 'none'" in csp and "sandbox allow-same-origin" in csp
    assert "allow-scripts" not in csp and "unsafe" not in csp
    page = client.get("/").get_data(as_text=True)
    tag = page[page.index('<iframe id="reader_frame"'):].split(">", 1)[0]
    assert 'sandbox="allow-same-origin' in tag and "allow-scripts" not in tag
