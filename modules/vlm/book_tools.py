"""! @file
@brief AI tools for books: tags and a jacket blurb from the configured chat model.

The books module only reads books: it offers tool slots in its editor (the
front-end hook registerBookTool) and the `books` service's content(rel) /
tag_vocabulary(). This file adds two routes, and static/book_tools.js registers
a button for each in the book editor when it finds the hook. The tags route adds
the model's tags to the book as suggestions through the `tagging` feature (as the
requester; it says so when tagging is off) and answers with them and
`applied: true`, so the editor only reloads its tag box; the describe route
answers with a `description` the book editor adds and autosaves. With the books
module off nothing registers and the routes say so.

A text book is sent as sampled TEXT (the opening and a spread of passages - a
400k-word novel is not going in a context window). A paged book with no text (a
comic, a scanned PDF) is sent its first page as the image, with any OCR
transcript the comic tools stored.
"""
import json
import re

from flask import jsonify, request

from . import client, keywords

## @brief Default prompts; each is an editable setting (vlm_prompt_<key>).
PROMPTS = {
    "book_tag": "Give 6-15 short lowercase tags for this book: genre and subgenre, main themes, "
                "setting (time / place), tone, and audience (e.g. 'young adult'). No author names, "
                "no title words, no 'book' / 'novel' / 'fiction' on its own. "
                "Respond ONLY as a JSON list of strings.",
    "book_describe": "Write a 3-5 sentence jacket blurb: what it is about, its tone, and who would "
                     "enjoy it. No spoilers past the opening act. Reply with the blurb only - no "
                     "preamble, no headings.",
}

## @brief Words that say nothing as a tag of a book.
_NOISE = {"book", "novel", "fiction", "tags", "tag", "ebook"}


def parse_tags(raw) -> list[str]:
    """! @brief Tags out of a chat reply: a JSON array (possibly fenced or inside
    prose), else comma / newline separated. Lowercased, de-duplicated, trimmed."""
    if isinstance(raw, (list, tuple)):
        items = list(raw)
    else:
        txt = str(raw or "")
        items = None
        m = re.search(r"\[.*\]", txt, re.S)
        if m:
            try:
                v = json.loads(m.group(0))
                if isinstance(v, list):
                    items = v
            except ValueError:
                pass
        if items is None:
            items = re.split(r"[,\n;]", re.sub(r"```\w*", "", txt))
    out, seen = [], set()
    for t in items:
        if isinstance(t, dict):
            t = t.get("tag") or t.get("name") or ""
        t = re.sub(r"^[\s\-*\d.)#\"']+|[\s\"'.]+$", "", str(t)).strip().lower()
        t = re.sub(r"\s+", " ", t)
        if t and len(t) <= 40 and t not in seen and t not in _NOISE:
            seen.add(t)
            out.append(t)
    limit = client.tag_max_words()
    if limit >= 0:
        # a book's tags run longer than an image's ("coming of age"): at least 3 words
        out, _ = keywords.clean(out, max_words=limit and max(3, limit))
    return out[:20]


def _intro(c) -> str:
    """! @brief The line that says which book this is."""
    who = ", ".join(c.get("authors") or []) or "an unknown author"
    s = f"This is a book titled {c.get('title') or c['rel_path']!r} by {who}"
    if c.get("series"):
        s += f", series {c['series']!r}"
    return s + ".\n"


def _ask(c, question: str) -> str:
    """! @brief One chat call about a book: its text, or its first page as the image."""
    if c.get("image") is not None:
        body = _intro(c) + "The image is its cover / first page.\n"
        if c.get("text"):
            body += f"Text read from its pages:\n{c['text']}\n"
        return client.call(body + "\n" + question, c["image"], "text") or ""
    return client.call(_intro(c) + question + "\n\nExcerpts:\n\n" + c["text"], None, "text") or ""


def register(host, configured):
    """! @brief Declare the book buttons and their prompts.
    @param configured  fn() -> True when an endpoint and a chat model are set."""
    for key, text in PROMPTS.items():
        host.add_config_key(f"vlm_prompt_{key}", default=text,
                            validate=lambda v: str(v) if v is not None else "")
    host.add_settings_field(key="vlm_prompt_book_tag", label="Book tags prompt", kind="textarea",
                            pane="module", help="The book's text (or first page) and the tags already "
                                                "used on the shelf are added to it.")
    host.add_settings_field(key="vlm_prompt_book_describe", label="Book blurb prompt",
                            kind="textarea", pane="module")

    def tr(key, **params):
        """! @brief This module's text `key` ("vlm.<key>" in locales/) in the request's language."""
        return host.core.t("vlm." + key, None, **params)

    def _prompt(key):
        return (host.config.get(f"vlm_prompt_{key}") or "").strip() or PROMPTS[key]

    def _content(body):
        if not configured():
            raise RuntimeError(tr("msg.not_configured"))
        books = host.get_service("books")
        if not books or not books.get("content"):
            raise RuntimeError(tr("msg.books_off"))
        c = books["content"](body.get("rel_path") or "")
        if not c:
            raise RuntimeError(tr("msg.open_book"))
        if not c.get("text") and c.get("image") is None:
            raise RuntimeError(tr("msg.no_text"))
        return books, c

    def _shown(tg, text):
        """! @brief A tag text as the model sees it: a general tag without "general:"."""
        p = tg.parse(text)
        return "|".join(p["path"]) if p and p["ns"] == "general" else text

    def _tags(body):
        """! @brief AI tags for a book, added to it as suggestions through the tagging feature."""
        api, tg = host.feature_api("tagging"), host.get_service("tagging")
        if api is None or tg is None:
            raise RuntimeError(tr("msg.tagging_off"))
        books, c = _content(body)
        vocab = [_shown(tg, t) for t in (books.get("tag_vocabulary") or (lambda **k: []))(limit=80)]
        q = _prompt("book_tag")
        if vocab:
            q += " Reuse these existing tags where they fit: " + ", ".join(vocab) + "."
        tags = parse_tags(_ask(c, q))
        if not tags:
            return {"success": False, "error": tr("msg.no_tags")}
        have = {t["tag"].casefold() for t in api.get(c["rel_path"])}
        new = [t for t in tags if (tg.parse(t) or {}).get("text", t).casefold() not in have]
        res = api.add(c["rel_path"], tags, confirmed=False)
        if not res.get("success"):
            return {"success": False, "error": res.get("error") or tr("msg.no_tags")}
        return {"tags": tags, "applied": True,
                "message": tr("msg.tags_added", n=len(new), tags=", ".join(new)) if new else tr("msg.no_new_tags")}

    def _describe(body):
        _books, c = _content(body)
        text = _ask(c, _prompt("book_describe")).strip()
        if not text:
            return {"success": False, "error": tr("msg.empty_response")}
        return {"description": text}

    def _route(fn):
        def view():
            try:
                out = fn(request.get_json(silent=True) or {})
            except RuntimeError as e:
                return jsonify({"success": False, "error": str(e)})
            except Exception as e:  # the endpoint failed: say so, don't 500
                host.logger.warning(f"vlm book tool: {e}")
                return jsonify({"success": False, "error": str(e) or type(e).__name__})
            out.setdefault("success", True)
            return jsonify(out)
        view.__name__ = "vlm_" + fn.__name__.strip("_")
        return view

    host.add_route("/api/vlm/book/tags", _route(_tags), methods=["POST"],
                   feature="ai.llm", level="write")
    host.add_route("/api/vlm/book/describe", _route(_describe), methods=["POST"],
                   feature="ai.llm", level="write")
