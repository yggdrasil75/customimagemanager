"""! @file
@brief The server has one way to run work and one way to load a model: no module makes a
thread, timer or pool beside the thread manager, and none keeps a model beside the registry."""
import ast
import os


ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

## @brief Programs of their own, not part of the server's process.
STANDALONE = {"upload.py", "native_build.py", "install_check.py", "service.py", "portable.py", "prefetch_models.py",
              "modules/trainer/remoteworker.py"}
## @brief The thread manager itself, and the link client that upload.py and the desktop app share.
THREADS_OK = {"modules/threading/thread_manager.py", "modules/remote_access/link.py"}
THREADS = {"Thread", "Timer", "ThreadPoolExecutor"}
## @brief Calls that build a model. Allowed only where the result goes into the registry.
LOADERS = {"InferenceSession", "YOLO", "from_pretrained", "SentenceTransformer", "FaceAnalysis", "RapidOCR",
           "Reader", "create_model", "create_metric", "Interpreter", "create_from_options", "FaceDetectorYN"}


def _sources():
    """! @brief (path, syntax tree) of the server's own sources: the top folder and modules/."""
    for base, dirs, files in os.walk(ROOT):
        dirs[:] = [d for d in dirs if d == "modules"] if base == ROOT else \
            [d for d in dirs if not d.startswith(".") and d not in ("tests", "node_modules", "__pycache__")]
        for f in files:
            rel = os.path.relpath(os.path.join(base, f), ROOT).replace(os.sep, "/")
            if f.endswith(".py") and f != "conftest.py" and rel not in STANDALONE:
                with open(os.path.join(ROOT, rel), encoding="utf-8") as fh:
                    yield rel, ast.parse(fh.read())


def _calls(tree):
    for n in ast.walk(tree):
        if isinstance(n, ast.Call):
            f = n.func
            yield (f.attr if isinstance(f, ast.Attribute) else getattr(f, "id", "")), n


def test_no_thread_beside_the_thread_manager():
    bad = [f"{rel}:{n.lineno} {name}" for rel, tree in _sources() if rel not in THREADS_OK
           for name, n in _calls(tree) if name in THREADS]
    assert not bad, "use thread_manager start / service / helper / every / later / queue / pool: " + ", ".join(bad)


def test_models_are_loaded_through_the_registry():
    bad = []
    for rel, tree in _sources():
        names = {name for name, _n in _calls(tree)}
        if names & LOADERS and not {"register", "provide_model"} & names and rel not in {
                "modules/esrgan/upscaler.py"}:
            bad.append(f"{rel}: {sorted(names & LOADERS)}")
    assert not bad, "a model is built outside model_registry.register: " + ", ".join(bad)


def test_only_provider_modules_hold_models():
    """! The core and modules that provide no capability ask the broker."""
    bad = []
    provides = {}
    trees = list(_sources())
    for rel, tree in trees:
        if rel.startswith("modules/"):
            provides.setdefault(rel.split("/")[1], False)
            provides[rel.split("/")[1]] |= any(name == "provide_model" for name, _n in _calls(tree))
    for rel, tree in trees:
        if rel in ("model_registry.py", "object_grouping.py"):
            continue
        owner = rel.split("/")[1] if rel.startswith("modules/") else None
        for name, n in _calls(tree):
            f = n.func
            if name == "acquire" and isinstance(f, ast.Attribute) and getattr(f.value, "id", "") == "model_registry" \
                    and not provides.get(owner):
                bad.append(f"{rel}:{n.lineno}")
    assert not bad, "ask the broker for a model: " + ", ".join(bad)


def test_using_holds_the_model(app):
    """! broker.using(): the raw model, held against unloading and against a second user."""
    import threading
    import model_registry
    broker = app.modules.broker
    lease, app.modules.model_broker._LEASE = app.modules.model_broker._LEASE, model_registry.lease
    model_registry.register("test:using", lambda: (lambda x: x + 1), cost_mb=1)
    broker.provide("test.using", "one", label="t", loader=lambda: model_registry.acquire("test:using"))
    try:
        seen = []
        with broker.using("test.using") as model:
            assert model(1) == 2 and model_registry.in_use("test:using")
            t = threading.Thread(target=lambda: seen.append(broker.request("test.using")(1)))
            t.start()
            t.join(0.3)
            assert not seen, "two users of one model at once"
        t.join(5)
        assert seen == [2] and not model_registry.in_use("test:using")
    finally:
        app.modules.model_broker._LEASE = lease
        broker._caps.pop("test.using", None), broker._providers.pop("test.using", None)
        model_registry.unload("test:using")