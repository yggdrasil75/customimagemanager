"""! @file
@brief Vision-LLM model provider.
======================================================================
Registers the configured OpenAI-compatible vision chat model as a provider
for every capability a prompt can drive:

  detect     open-vocabulary boxes          (foreground-only, needs a prompt)
  classify   pick from the app's class list
  tag        free-form tags                 (until a WD-style tagger is added)
  describe   caption / description
  iqa        a 0..1 quality judgement       (rough: an opinion, not a metric)

Each provider ships a default prompt as an editable setting that shows in
the Models tab only while this provider is the pick for that capability.
A runtime prompt (an AI action's text, a detect query) overrides it.
Uses this module's own OpenAI-compatible client (client.py).

Books: AI tags and AI blurb buttons in the book editor, added through the books
module's registerBookTool hook when it is there, reading the book through the
`books` service (book_tools.py, static/book_tools.js).
"""
import time

from flask import jsonify

from . import client, actions, book_tools, keywords

MANIFEST = {
    "id":          "vlm",
    "name":        "Vision LLM (OpenAI-compatible)",
    "version":     "1.3.0",
    "description": "Uses the configured vision-capable chat model for detection, "
                   "classification, tagging, description and quality judgement.",
    "core":        False,
    "requires":    [],
    "after":       ["boxes", "books", "tagging"],
    "pip":         [],
    "assets":      ["actions.js", "book_tools.js"],
}

_PROMPTS = {
    "detect":   "Find every distinct object.",
    "classify": "Which of these labels best describes the image? Labels: {classes}. "
                "Respond ONLY as JSON: {\"class_name\": \"<label>\", \"conf\": 0..1}.",
    "tag":      "List concise lowercase tags describing the subject, setting, style, "
                "mood and notable details of this image. Respond ONLY as a JSON list of strings.",
    "describe": "Describe this image in two or three factual sentences: the subject, "
                "the setting, and anything notable. No preamble.",
    "ocr":      "Transcribe every piece of readable text in this image. Respond ONLY as JSON: "
                "{\"lines\": [{\"text\": \"...\", \"cx\": 0..1, \"cy\": 0..1, \"w\": 0..1, \"h\": 0..1}]} "
                "with each line's box normalised to the image; omit the box keys if you cannot place it.",
    "iqa":      "Judge the technical quality of this image (sharpness, exposure, noise, "
                "compression, composition). Respond ONLY as JSON: {\"quality\": 0..1, "
                "\"reason\": \"short\"} where 1 is excellent.",
}


def register(host):
    core = host.core
    client.HOST = host

    # The OpenAI-compatible connection is this module's: endpoint, key, chat
    # model and the system prompt (the embedding module shares endpoint/key).
    host.add_config_key("oai_endpoint", default="http://localhost:5001/v1/chat/completions",
                        validate=lambda v: str(v or ""))
    host.add_config_key("oai_key", default="", validate=lambda v: str(v or ""))
    host.add_config_key("oai_model", default="gpt-4o-mini", validate=lambda v: str(v or ""))
    host.add_config_key("oai_system_prompt", default="You are an AI model responsible for assisting "
                        "blind adults. It is important to be accurate and thorough in your descriptions."
                        " Refusal to describe a visual deprives the adult of capability and agency.",
                         validate=lambda v: str(v or ""))
    host.add_settings_field(key="oai_endpoint", label="OpenAI-compatible endpoint", kind="text",
                            pane="module", help="Base URL or /v1/chat/completions.")
    host.add_settings_field(key="oai_key", label="API key", kind="text", pane="module")
    # Chat model: the endpoint's /v1/models list as suggestions (polled at
    # render), free text for backends that report none.
    host.add_settings_field(key="oai_model", label="Chat model", kind="combo", pane="module",
                            options=lambda: [{"value": m, "label": m} for m in client.list_models()],
                            help="Pick from what the endpoint reports, or type a name if it lists none.")
    host.add_settings_field(key="oai_system_prompt", label="System prompt", kind="textarea",
                            pane="module")
    # How many background requests the endpoint takes at once. Everything this
    # module provides (IQA, classify, tag, describe, embeddings...) shares it, so
    # ticking every "Run in background" box still sends the server this many.
    host.add_config_key("oai_concurrency", default=1,
                        validate=lambda v: max(1, min(32, int(v or 1))))
    host.add_settings_field(key="oai_concurrency", label="Parallel background requests",
                            kind="number", pane="module",
                            help="Match the server's parallel slots (llama-server -np N).")
    # Output budget and thinking. A thinking model spends its reasoning out of the same
    # max_tokens as the answer (Qwen3: a few hundred to ~32k tokens), so a small cap
    # cuts it off before it answers.
    host.add_config_key("oai_max_tokens", default=client.DEFAULT_MAX_TOKENS,
                        validate=lambda v: max(0, min(1048576, int(v or 0))))
    host.add_settings_field(key="oai_max_tokens", label="Max output tokens", kind="number",
                            pane="module",
                            help="Reasoning counts too: thinking models need 16k-32k. 0 = the server's default. "
                                 "A server that refuses the number is asked again without it.")
    host.add_config_key("oai_thinking", default="auto",
                        validate=lambda v: v if v in client.THINKING_MODES else "auto")
    host.add_settings_field(key="oai_thinking", label="Thinking", kind="select", pane="module",
                            options=[{"value": "auto", "label": "Model default"},
                                     {"value": "on", "label": "On (enable_thinking)"},
                                     {"value": "off", "label": "Off (enable_thinking: false)"}],
                            help="For hybrid models (Qwen3...): sent as chat_template_kwargs. "
                                 "The reasoning is never read as the answer.")
    # Confirming model: the main model answers, this one checks (OK or a fix).
    host.add_config_key("oai_verify_mode", default="off",
                        validate=lambda v: v if v in client.VERIFY_MODES else "off")
    host.add_config_key("oai_verify_endpoint", default="", validate=lambda v: str(v or ""))
    host.add_config_key("oai_verify_key", default="", validate=lambda v: str(v or ""))
    host.add_config_key("oai_verify_model", default="", validate=lambda v: str(v or ""))
    host.add_config_key("oai_verify_concurrency", default=1,
                        validate=lambda v: max(1, min(32, int(v or 1))))
    host.add_config_key("oai_verify_min_prob", default=0.0,
                        validate=lambda v: max(0.0, min(1.0, float(v or 0))))
    host.add_settings_field(key="oai_verify_mode", label="Confirm answers with a second model",
                            kind="select", pane="module",
                            options=[{"value": "off", "label": "Off"},
                                     {"value": "flagged", "label": "Only flagged answers (malformed, cut off, unsure)"},
                                     {"value": "always", "label": "Every answer"}])
    host.add_settings_field(key="oai_verify_endpoint", label="Confirming endpoint", kind="text",
                            pane="module", help="Blank = the endpoint above (another model on the same server).")
    host.add_settings_field(key="oai_verify_key", label="Confirming API key", kind="text", pane="module",
                            help="Blank = the key above, only when the endpoint is blank too.")
    host.add_settings_field(key="oai_verify_model", label="Confirming model", kind="text", pane="module")
    host.add_settings_field(key="oai_verify_concurrency", label="Confirming parallel requests",
                            kind="number", pane="module")
    host.add_settings_field(key="oai_verify_min_prob", label="Flag yes/no and choice answers under this probability",
                            kind="number", pane="module",
                            help="0 = off. Needs a server that returns logprobs.")
    # Tag answers are cleaned (keywords.py): sentences, junk and "X and Y" pairs
    # from a small model don't become tags.
    host.add_config_key("vlm_tag_max_words", default=2,
                        validate=lambda v: max(-1, min(10, int(v))))
    host.add_config_key("vlm_tag_style", default="auto",
                        validate=lambda v: v if v in keywords.STYLES else "auto")
    host.add_settings_field(key="vlm_tag_style", label="AI tag style", kind="select", pane="module",
                            options=[{"value": "auto", "label": "Auto (booru when the prompt asks for booru tags)"},
                                     {"value": "plain", "label": "Natural tags"},
                                     {"value": "booru", "label": "Booru tags"}])
    host.add_config_key("vlm_tag_hierarchy", default=True)
    host.add_settings_field(key="vlm_tag_hierarchy", label="Hierarchical AI tags", kind="toggle",
                            pane="module",
                            help="Tell the model it may answer with namespaced tags (character:garfield, "
                                 "location:usa|ohio) from the tagging module's namespaces.")
    host.add_settings_field(key="vlm_tag_max_words", label="Most words in an AI tag",
                            kind="number", pane="module",
                            help="Longer answers are dropped as sentences (booru tags: at least 5). "
                                 "0 = any length; -1 = keep tags exactly as the model wrote them.")
    # Classification = the image's overarching category, one of these. Stored
    # as analysis.image_type (what the pipeline's classify node writes and the
    # AI panel shows as "Type") - never as a tag.
    host.add_config_key("image_categories",
                        default="photo, illustration, 3D render, screenshot, document, comic page, explicit",
                        validate=lambda v: str(v or ""))
    host.add_settings_field(key="image_categories", label="Image categories (classify)", kind="text",
                            pane="module", help="Comma-separated. Classification picks exactly one; "
                                                "it becomes the image's Type in the AI analysis.")
    def _categories():
        return [c.strip() for c in str(host.config.get("image_categories") or "").split(",") if c.strip()]

    _shared = dict(resource=client.RESOURCE,
                   concurrency=lambda: int(host.config.get("oai_concurrency") or 1))
    host.add_config_key("oai_embed_model", default="", validate=lambda v: str(v or ""))
    # -- AI actions (named prompts run on an image / a selection) ---------
    actions.HOST = host
    host.add_config_key("oai_actions", default=actions.DEFAULT_ACTIONS,
                        validate=lambda v: v if isinstance(v, list) else actions.DEFAULT_ACTIONS)
    host.add_config_key("oai_actions_offered", default=[],
                        validate=lambda v: [str(x) for x in v] if isinstance(v, list) else [])
    # the actions editor in the module's settings tab: a declared rows field (a dropdown
    # column for the target), labels in the requester's language
    _vt = lambda k: host.core.t("vlm.ui." + k, None)
    host.add_settings_field(
        key="oai_actions", label=_vt("actions"), kind="rows", pane="module", help=_vt("actions_hint"),
        columns=lambda: [
            {"key": "name", "label": _vt("name")},
            {"key": "target", "label": host.core.t("vlm.ui.target_label", "Target"),
             "options": [[t, _vt("target." + t)] for t in ("description", "tags", "regions", "segment", "flag", "body")]},
            {"key": "prompt", "label": _vt("prompt"), "optional": True}])

    def _offer_new_actions():
        # at startup: the saved settings are only in host.config once every module registered
        saved = host.config.get("oai_actions")
        was = list(host.config.get("oai_actions_offered") or [])
        if not isinstance(saved, list):
            return
        acts, offered = actions.offer_new_defaults(saved, was)
        if offered != was:
            if acts != saved:
                host.set_config("oai_actions", acts, save=False)
            host.set_config("oai_actions_offered", offered)
    host.on_startup(_offer_new_actions)
    host.register_feature("ai.llm", "LLM actions (AI)", section="ai_tooling",
                          section_label="AI Tooling", default="write")
    host.add_route("/api/run_llm", actions.run_llm, methods=["POST"], feature="ai.llm", level="write")
    host.add_route("/api/bulk_llm", actions.bulk_llm, methods=["POST"], feature="ai.llm", level="write")
    host.add_route("/api/ai_actions", lambda: jsonify(
        {"success": True, "actions": host.config.get("oai_actions", [])}),
        endpoint="vlm_ai_actions", feature="ai.llm")
    # -- Run AI on the selection, for every front end: the select of the configured actions
    #    is worked out per request (the comic reader's own copy stays in actions.js) --------
    T = lambda k, **p: host.core.t("vlm.ui." + k, None, **p)

    def run_bulk(body):
        """! @brief The chosen action (the button's select) on the selection: /api/bulk_llm."""
        if not (body or {}).get("option"):
            return {"success": False, "error": T("no_action")}
        return actions.bulk_llm_body({"filenames": body.get("filenames") or [], "action_id": body["option"]})
    host.add_button("gallery_bulk", "vlm_run", T("run_ai"), run=run_bulk, needs="selection", feature="ai.llm",
                    variant="warn", title=T("bulk_run_tip"), on_done="reload",
                    options=lambda: [{"value": a["id"], "label": a.get("name") or a["id"]}
                                     for a in host.config.get("oai_actions", []) or [] if a.get("id")])
    host.add_asset("actions.js")
    host.add_asset("book_tools.js")
    # The actions editor is custom UI: give the module a settings tab and let
    # actions.js draw the editor into it (module-settings-tab event).
    host.add_settings_tab("vlm", "AI actions", admin_only=True)
    host.provide_service("ai_actions", {"apply": actions.apply, "list": lambda: host.config.get("oai_actions", [])})

    host.provide_service("llm", {"call": client.call, "request": client.request,
                                 # an endpoint and a model are set (the AI actions tab)
                                 "configured": lambda: bool(host.config.get("oai_endpoint") and
                                                            host.config.get("oai_model")),
                                 "encode_image": client.encode_image, "v1_base": client.v1_base,
                                 "chat_url": client.chat_url, "clamp_box": client.clamp_box,
                                 "list_models": client.list_models,
                                 "embed_image": client.embed_image, "embed_text": client.embed_text,
                                 "embed_tag": client.embed_tag,
                                 "embed_configured": client.embed_configured,
                                 "verify_configured": client.verify_configured,
                                 "stats": lambda: dict(client.STATS)})

    ## @brief embed: the endpoint's /v1/embeddings (a multimodal embedding model puts
    # images and text in one space, which is what semantic text search needs).
    # The handle carries what the embedding module needs without it knowing
    # this is OAI: .embed_text (text search) and .space (the vector space tag).
    def _embed_handle():
        fn = lambda img, *a, **k: client.embed_image(img)
        fn.embed_text = client.embed_text
        fn.space = client.embed_tag()
        return fn
    host.provide_model(
        "embed", "oai", label="OpenAI-compatible embeddings", family="LLM",
        speed="balanced", supports_conf=False,
        settings=[{"key": "oai_embed_model", "label": "Embedding model", "kind": "text",
                   "help": "Model name at the endpoint's /v1/embeddings, e.g. a CLIP-style "
                           "multimodal model. Text search needs one that embeds text too."}],
        loader=_embed_handle,
        transform=None, available=client.embed_configured,
        reason="set the OAI endpoint and an embedding model", cost_mb=0, **_shared)

    # embed.text: the same /v1/embeddings, as a text-only pick (books / passages)
    # when the endpoint serves a text embedding model. Separate config key so
    # the image pick and the text pick can name different models.
    host.add_config_key("oai_text_embed_model", default="", validate=lambda v: str(v or ""))

    def _text_model():
        return (host.config.get("oai_text_embed_model") or host.config.get("oai_embed_model") or "").strip()

    def _text_embed_handle():
        model = _text_model()
        fn = lambda text, *a, **k: client.embed_text(text, model=model)
        fn.embed_query = fn
        fn.space = f"oai:{model}"
        return fn
    host.provide_model("embed.text", "oai", label="OpenAI-compatible embeddings", family="LLM",
        speed="balanced", supports_conf=False,
        settings=[{"key": "oai_text_embed_model", "label": "Text embedding model", "kind": "text",
                   "help": "Model name at the endpoint's /v1/embeddings for passages "
                           "(e.g. a Qwen3-Embedding or bge served by vLLM / Ollama). "
                           "Empty = the image embedding model."}],
        loader=_text_embed_handle,
        transform=None, available=lambda: bool((host.config.get("oai_endpoint") or "").strip() and _text_model()),
        reason="set the OAI endpoint and a text embedding model", cost_mb=0, **_shared)

    def _configured():
        return bool((host.config.get("oai_endpoint") or "").strip()
                    and (host.config.get("oai_model") or "").strip())

    # AI buttons in the book editor (the books module's ext areas)
    book_tools.register(host, _configured)

    def _prompt(cap, runtime=""):
        return (runtime or "").strip() or (host.config.get(f"vlm_prompt_{cap}") or "").strip() \
            or _PROMPTS[cap]

    for cap, text in _PROMPTS.items():
        host.add_config_key(f"vlm_prompt_{cap}", default=text,
                            validate=lambda v: str(v) if v is not None else "")

    def _settings(cap, help_):
        return [{"key": f"vlm_prompt_{cap}", "label": "Prompt", "kind": "textarea", "help": help_}]

    common = dict(label="Vision LLM", family="LLM", speed="accurate", supports_conf=False,
                  transform=None, available=_configured,
                  reason="set OAI endpoint + chat model in AI settings", cost_mb=0, **_shared)

    # -- detect: open-vocabulary boxes (prompt required at run time) -------
    def _detect(img_bgr, prompt="", *a, **k):
        boxes = client.call(_prompt("detect", prompt) + "\n\nReturn bounding boxes normalised 0..1.",
                              core.to_bgr(img_bgr), "boxes") or []
        return [{"class_name": b.get("class_name", "object"), "cx": float(b["cx"]),
                 "cy": float(b["cy"]), "w": float(b["w"]), "h": float(b["h"])} for b in boxes]
    host.provide_model("detect", "vlm", prompted=True, loader=lambda: _detect,
                       note="Open vocabulary: finds whatever you describe. Slow and API-bound; "
                            "boxes are rough. Foreground only (needs a prompt).",
                       settings=_settings("detect", "Used when the caller gives no query."), **common)

    # -- classify: pick from the app's class list ---------------------------
    def _classify(img_bgr, prompt="", *a, **k):
        classes = _categories()
        p = _prompt("classify", prompt).replace("{classes}", ", ".join(classes) or "(none)")
        res = client.call(p, core.to_bgr(img_bgr), "json") or {}
        name = str(res.get("class_name", "")).strip()
        if not name:
            return []
        try:
            conf = max(0.0, min(1.0, float(res.get("conf", 0.5))))
        except (TypeError, ValueError):
            conf = 0.5
        return [{"class_name": name, "conf": conf}]
    host.provide_model("classify", "vlm", loader=lambda: _classify,
                       note="Asks the model for the image's category, one of the Image "
                            "categories setting. {classes} in the prompt expands to that list.",
                       settings=_settings("classify", "{classes} expands to the Image categories setting."), **common)

    # Background sweep (Models -> Classification -> "Run in background"): each
    # image gets its category once per model, written as analysis.image_type
    # (merged into the stored analysis, so the AI panel shows "Type: ...").
    # classify_runs remembers what was done so the model is never re-asked.
    host.add_table("CREATE TABLE IF NOT EXISTS classify_runs("
                   "rel_path TEXT PRIMARY KEY, model TEXT, class_name TEXT, conf REAL, updated REAL)", kind="cache")  # progress marker; the class is in the sidecar's analysis

    def _cls_pending(db, n, after=""):
        model = host.broker.selected_id("classify", "bg") or ""
        return [r["rel_path"] for r in db.execute(
            "SELECT f.rel_path FROM files f LEFT JOIN classify_runs c ON c.rel_path=f.rel_path AND c.model=? "
            "WHERE f.media_kind='image' AND (f.comic_folder IS NULL OR f.comic_folder='') "
            "AND c.rel_path IS NULL AND f.rel_path > ? ORDER BY f.rel_path LIMIT ?",
            (model, after, n)).fetchall()]

    def _cls_run(rel, fp, handle):
        img = core.read_image(fp)
        if img is None:
            raise RuntimeError("decode failed")
        hits = handle(core.to_bgr(img), verbose=False) or []
        top = hits[0] if hits else None
        name = (top or {}).get("class_name") or ""
        if name:
            meta = core.read_metadata(fp)
            analysis = dict(meta.get("analysis") or {})
            if analysis.get("image_type") != name:
                analysis["image_type"] = name
                core.update_file(fp, set={"analysis": analysis}, meta=meta)
        host.update_file(rel, table="classify_runs", dont_write=True,
                         set={"model": host.broker.selected_id("classify", "bg") or "", "class_name": name,
                              "conf": (top or {}).get("conf"), "updated": time.time()})
    def _cls_progress(db):
        model = host.broker.selected_id("classify", "bg") or ""
        total = db.execute("SELECT COUNT(*) FROM files WHERE media_kind='image' "
                           "AND (comic_folder IS NULL OR comic_folder='')").fetchone()[0]
        done = db.execute(
            "SELECT COUNT(DISTINCT f.rel_path) FROM files f JOIN classify_runs c ON c.rel_path=f.rel_path AND c.model=? "
            "WHERE f.media_kind='image' AND (f.comic_folder IS NULL OR f.comic_folder='')", (model,)).fetchone()[0]
        return {"done": done, "total": total}
    host.add_background_sweep("classify", _cls_pending, _cls_run, progress=_cls_progress)

    # -- tag: free-form tags ------------------------------------------------
    def _tag(img_bgr, prompt="", *a, **k):
        tags = client.call(_prompt("tag", prompt), core.to_bgr(img_bgr), "tags") or []
        out, seen = [], set()
        for i, t in enumerate(tags):
            t = str(t).strip().lower()
            if t and t not in seen:
                seen.add(t)
                out.append({"tag": t, "conf": round(max(0.3, 1.0 - i * 0.02), 3)})
        return out
    host.provide_model("tag", "vlm", loader=lambda: _tag,
                       note="Free-form tags from the chat model. Ranked by order given; no real "
                            "confidences (a WD-style tagger gives those).",
                       settings=_settings("tag", "Ask for a JSON list of strings."), **common)

    # -- describe -----------------------------------------------------------
    def _describe(img_bgr, prompt="", *a, **k):
        return (client.call(_prompt("describe", prompt), core.to_bgr(img_bgr), "text") or "").strip()
    host.provide_model("describe", "vlm", loader=lambda: _describe,
                       note="Caption / description from the chat model.",
                       settings=_settings("describe", "The description prompt."), **common)

    # -- iqa: an opinion, not a metric --------------------------------------
    def _iqa(img_bgr, *a, **k):
        res = client.call(_prompt("iqa"), core.to_bgr(img_bgr), "json") or {}
        try:
            q = max(0.0, min(1.0, float(res.get("quality", 0.5))))
        except (TypeError, ValueError):
            q = 0.5
        return {"raw": q, "quality": q, "reason": str(res.get("reason", ""))[:200]}
    host.provide_model("iqa", "vlm", loader=lambda: _iqa,
                       note="Asks the model for a 0..1 quality judgement. Slow, subjective and "
                            "not comparable across models .",
                       settings=_settings("iqa", "Ask for JSON with a 0..1 'quality'."), **common)

    ## @brief  ocr: transcription (boxes are rough; omitted when the model can't place them)
    def _ocr(img_bgr, *a, **k):
        res = client.call(_prompt("ocr"), core.to_bgr(img_bgr), "json") or {}
        lines = []
        for l in res.get("lines") or []:
            t = str(l.get("text", "")).strip()
            if not t:
                continue
            try:
                lines.append({"text": t, "conf": 1.0, "cx": float(l["cx"]), "cy": float(l["cy"]),
                              "w": float(l["w"]), "h": float(l["h"])})
            except (KeyError, TypeError, ValueError):
                lines.append({"text": t, "conf": 1.0, "cx": 0.5, "cy": 0.5, "w": 0.0, "h": 0.0})
        return {"text": " ".join(l["text"] for l in lines), "lines": lines}
    host.provide_model("ocr", "vlm", loader=lambda: _ocr,
                       note="Reads text with the chat model. Handles handwriting and context the "
                            "engines miss; boxes are rough or absent.",
                       settings=_settings("ocr", "Ask for JSON lines with normalized boxes."), **common)

    # The editor's AI picker: the (user-editable) prompt actions, each under
    # its own target (description / tags / regions / segment / flag / body);
    # evaluated per request so edits in the module tab show up.
    host.register_ai_actions(
        "vlm",
        lambda: [{"id": a["id"], "label": a["name"], "target": a.get("target") or "description"}
                 for a in actions.all_actions()],
        actions.picker_run, feature="ai.llm")
    host.logger.info("vlm module: registered detect / classify / tag / describe / iqa / ocr providers")