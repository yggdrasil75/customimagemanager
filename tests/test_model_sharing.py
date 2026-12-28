"""! @file
@brief Models sharing memory: room is made before a load, the least recently used goes
first, and what is in use, just asked for by a request or kept by a batch job goes last."""
import threading

import pytest

import model_registry


class Model:
    pass


@pytest.fixture
def reg(monkeypatch):
    """! @brief A registry on a fake card with 1000 MB to fill (activations: at least 100)."""
    monkeypatch.setattr(model_registry, "_detected_vram_mb", lambda: 1000 / model_registry.VRAM_BUDGET_FRAC)
    monkeypatch.setattr(model_registry, "_used_vram_mb", lambda: 0.0)
    monkeypatch.setattr(model_registry, "_measure_cost", lambda before, dev: 0.0)
    monkeypatch.setattr(model_registry, "WORK_MIN_MB", 100)
    monkeypatch.setattr(model_registry, "WORK_FRAC", 0.0)
    monkeypatch.setattr(model_registry, "ROOM_WAIT_SECONDS", 0.2)
    return model_registry.ModelRegistry()


def _add(reg, key, cost, gpu=True, loader=Model):
    reg.register(key, loader, cost_mb=cost, gpu=gpu)


def _use(reg, key):
    """! @brief Acquire a model on another thread, outside this one's track() blocks."""
    t = threading.Thread(target=reg.acquire, args=(key,))
    t.start()
    t.join(5)


def _loaded(reg):
    return {k for k, loaded, _c, _g in reg.status() if loaded}


def test_room_is_made_before_the_load(reg):
    seen = {}
    _add(reg, "a", 400)
    _add(reg, "b", 400)
    _add(reg, "c", 400, loader=lambda: seen.update(at_load=_loaded(reg)) or Model())
    for k in "abc":
        assert reg.acquire(k)
    assert seen["at_load"] == {"b"} and _loaded(reg) == {"b", "c"}


def test_model_in_use_stays_and_the_load_still_happens(reg):
    _add(reg, "a", 800)
    _add(reg, "b", 800)
    reg.acquire("a")
    with reg.lease("a"):
        assert reg.acquire("b") and _loaded(reg) == {"a", "b"}
    assert len(_loaded(reg)) == 1


def test_load_waits_for_a_model_in_use_elsewhere(reg, monkeypatch):
    monkeypatch.setattr(model_registry, "ROOM_WAIT_SECONDS", 5.0)
    seen = {}
    _add(reg, "a", 800)
    _add(reg, "b", 800, loader=lambda: seen.update(at_load=_loaded(reg)) or Model())
    reg.acquire("a")
    leased, let_go = threading.Event(), threading.Event()

    def use():
        with reg.lease("a"):
            leased.set()
            let_go.wait(5)
    t = threading.Thread(target=use)
    t.start()
    assert leased.wait(5)
    threading.Timer(0.2, let_go.set).start()
    assert reg.acquire("b") and seen["at_load"] == set()
    t.join(5)


def test_requested_and_kept_models_go_last(reg):
    who = {"p": 6}
    reg.set_sources(priority=lambda: who["p"])
    for k in ("asked", "kept", "sweep", "new", "newer"):
        _add(reg, k, 300)
    who["p"] = 0
    reg.acquire("asked")
    who["p"] = 6
    with reg.track(keep=True) as keys:
        reg.acquire("kept")
    assert keys == {"kept"} and not reg._kept
    with reg.track(keep=True):
        reg.acquire("kept")
        for k in ("sweep", "new", "newer"):
            _use(reg, k)
            assert _loaded(reg) == {"asked", "kept", k}


def test_cpu_models_share_the_ram_budget(reg):
    free = {"mb": 500.0}
    reg.set_sources(ram_headroom=lambda: free["mb"])
    _add(reg, "a", 300, gpu=False)
    _add(reg, "b", 300, gpu=False)
    _add(reg, "g", 300)
    reg.acquire("g")
    reg.acquire("a")
    free["mb"] = 200.0
    reg.acquire("b")
    assert _loaded(reg) == {"g", "b"}


def test_out_of_memory_unloads_the_rest_and_tries_again(reg):
    tries = []

    def loader():
        tries.append(_loaded(reg))
        if len(tries) == 1:
            raise RuntimeError("CUDA out of memory. Tried to allocate 2 GiB")
        return Model()
    _add(reg, "a", 100)
    _add(reg, "b", 100, loader=loader)
    reg.acquire("a")
    assert reg.acquire("b") is not None and tries == [{"a"}, set()] and reg.error("b") == ""


def test_failed_load_gives_its_reservation_back(reg):
    held = []

    class Res:
        def __enter__(self):
            held.append(1)

        def __exit__(self, *exc):
            held.pop()

        def settle(self):
            pass
    reg.set_memory_hook(lambda cost, gpu: Res())
    _add(reg, "a", 100, loader=lambda: 1 / 0)
    assert reg.acquire("a") is None and held == []


def test_unload_idle_spares_what_is_in_use(reg):
    _add(reg, "a", 100)
    _add(reg, "b", 100)
    reg.acquire("a")
    reg.acquire("b")
    assert reg.unload_idle(older_than=60) == []
    with reg.lease("a"):
        assert reg.unload_idle() == ["b"] and reg.in_use("a")
    assert reg.unload_idle() == ["a"]


def test_other_programs_shrink_the_budget(reg, monkeypatch):
    assert reg.vram_budget_mb() == 1000
    monkeypatch.setattr(model_registry, "_used_vram_mb", lambda: 600.0)
    assert reg.vram_budget_mb() == 400
