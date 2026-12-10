"""! @file
@brief register_feature gives a module a usable feature: permission levels, an
owner, machine availability (503 for everyone when it can't run), actions other
modules call through host.feature_api with the requester's level checked, and a
startup report of gates on features nobody registered. Plus the end-to-end case:
a character card (v2) module built only from host APIs, no core file touched."""
import base64
import json
import os

import pytest
from flask import g
from PIL import Image, PngImagePlugin

from modules.host import FeatureDenied

VIEWER = {"id": 98, "username": "featviewer", "is_admin": False, "role": "viewer",
          "features": {}}


@pytest.fixture
def as_module(host):
    """! @brief Run registrations as if module `mid` were registering."""
    saved = host._current_module

    def enter(mid):
        host._current_module = mid
    yield enter
    host._current_module = saved


def _in_request(app, user):
    ctx = app.app.test_request_context("/")
    ctx.push()
    g.user = user
    return ctx


def test_register_feature_records_owner_and_catalog(app, host, as_module):
    as_module("cimtest_feat")
    host.register_feature("cimtest.owned", "Owned by a test module", section="cimtest",
                          section_label="Test", default="read")
    assert app.features.owner("cimtest.owned") == "cimtest_feat"
    cat = app.features.catalog()
    entry = next(f for s in cat["sections"] if s["key"] == "cimtest" for f in s["features"])
    assert entry["module"] == "cimtest_feat" and entry["unavailable"] is None


def test_unavailable_feature_is_refused_for_everyone(app, host, client, as_module):
    as_module("cimtest_feat")
    state = {"ok": False}
    host.register_feature("cimtest.needs_thing", "Needs a thing", section="cimtest",
                          available=lambda: state["ok"], reason="thing not installed")
    assert app.features.unavailable_reason("cimtest.needs_thing") == "thing not installed"
    assert app.capabilities.capability_denials().get("cimtest.needs_thing") is False
    assert not host.can("cimtest.needs_thing", "read")  # outside a request too
    state["ok"] = True
    assert host.can("cimtest.needs_thing", "write")


def test_can_checks_levels(app, host, as_module):
    as_module("cimtest_feat")
    host.register_feature("cimtest.level", "Levels", section="cimtest", default="read")
    ctx = _in_request(app, {**VIEWER, "features": {"cimtest.level": 1}})
    try:
        assert host.can("cimtest.level", "read")
        assert not host.can("cimtest.level", "write")
        assert not host.can("cimtest.never_registered", "read")
    finally:
        ctx.pop()


def test_feature_actions_check_the_requester(app, host, as_module):
    as_module("cimtest_feat")
    calls = []
    host.register_feature("cimtest.act", "Actions", section="cimtest", actions={
        "peek": {"fn": lambda x: calls.append(("peek", x)) or x * 2, "level": "read",
                 "description": "double it", "params": {"type": "object"}},
        "poke": lambda x: calls.append(("poke", x)),
    })
    as_module("cimtest_other")
    api = host.feature_api("cimtest.act")
    assert api is not None and sorted(dir(api)) == ["peek", "poke"]
    assert api.peek(2) == 4                                   # outside a request: allowed
    assert host.feature_api("cimtest.nothing") is None
    ctx = _in_request(app, {**VIEWER, "features": {"cimtest.act": 1}})
    try:
        assert api.peek(3) == 6
        with pytest.raises(FeatureDenied):
            api.poke(1)                                       # write needed, read held
        names = {a["action"] for a in host.feature_actions_for("cimtest.act")}
        assert names == {"peek"}
    finally:
        ctx.pop()
    assert ("poke", 1) not in calls
    with pytest.raises(ValueError):
        host.add_feature_actions("cimtest.unregistered", {"x": lambda: 1})


def test_unregistered_gates_are_reported(host, as_module):
    as_module("cimtest_feat")
    host._ref_feature("cimtest.typo_feature", "button x")
    assert ("cimtest.typo_feature", "cimtest_feat", "button x") in host.unregistered_features()
    host.feature_refs.pop()


def test_every_gate_names_a_registered_feature(host):
    """! @brief A route, button, pane or search provider gated on a key no loaded module
    registers refuses every non-admin: a typo, or a feature of a module that is off
    (gate on your own feature; check another module's with host.can / feature_api)."""
    missing = [f"{mod or 'core'}: {where} -> {key!r}" for key, mod, where in host.unregistered_features()]
    assert not missing, "gated on unregistered features:\n" + "\n".join(missing)


# -- a character card module, from host APIs only ------------------------------------------
CHARA_NS = "https://example.invalid/ns/chara/1.0/"


def _register_chara(host):
    """! @brief What modules/chara/module.py would hold: no core file changes."""
    meta = host.get_service("metadata")
    meta.declare_xmp_namespace("chara", CHARA_NS, title="Character card", open=True)
    meta.declare_field("character_card", ["png:chara", "xmp:chara:Card"], codec="base64json",
                       label="Character card", feature="chara.cards",
                       index=lambda v: {"name": (v.get("data") or {}).get("name")})
    pending = {}

    def before_convert(spool_path, filename, rel_path):
        # the upload becomes a JXL: keep the card the PNG carried
        if meta.png_text.is_png(spool_path):
            raw = meta.png_text.read(spool_path, ["chara"]).get("chara")
            if raw:
                pending[rel_path] = raw

    def stored(rel_path, filename):
        raw = pending.pop(rel_path, None)
        if raw:
            card = meta.codecs["base64json"][0](raw)
            meta.write(rel_path, {"character_card": card})

    host.on("upload.before_convert", before_convert)
    host.on("upload.stored", stored)
    host.register_feature("chara.cards", "Character cards (read=view, write=edit)",
                          section="chara", section_label="Character cards", default="read",
                          actions={
                              "get": {"fn": lambda rel: meta.read(rel, ["character_card"])["character_card"],
                                      "level": "read"},
                              "set": {"fn": lambda rel, card: meta.write(rel, {"character_card": card}),
                                      "level": "write"},
                          })
    return before_convert, stored


def test_character_card_module_needs_no_core_change(app, host, client, upload, tmp_path, as_module):
    as_module("chara")
    hooks = _register_chara(host)
    try:
        card = {"spec": "chara_card_v2", "spec_version": "2.0",
                "data": {"name": "Ada", "description": "A test card", "tags": ["test"]}}
        info = PngImagePlugin.PngInfo()
        info.add_text("chara", base64.b64encode(json.dumps(card).encode()).decode())
        src = str(tmp_path / "ada_card.png")
        Image.new("RGB", (64, 64), (90, 30, 160)).save(src, "PNG", pnginfo=info)

        rel = upload.file(src, "ada_card.png")
        cards = host.feature_api("chara.cards")
        assert cards.get(rel) == card                    # survived the conversion, in XMP
        found = client.get("/api/list", query_string={"q": "meta:character_card.name:Ada"}).get_json()
        assert [f["filename"] for f in found["files"]] == [rel]  # the index holds the card's name

        card["data"]["name"] = "Ada Lovelace"
        assert cards.set(rel, card)["success"]
        assert cards.get(rel)["data"]["name"] == "Ada Lovelace"

        ctx = _in_request(app, {**VIEWER, "features": {"chara.cards": 1}})
        try:
            assert cards.get(rel)["data"]["name"] == "Ada Lovelace"
            with pytest.raises(FeatureDenied):
                cards.set(rel, card)
        finally:
            ctx.pop()
    finally:
        host.event_hooks["upload.before_convert"].remove(hooks[0])
        host.event_hooks["upload.stored"].remove(hooks[1])
