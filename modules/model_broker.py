"""! @file
@brief The model capability broker.

Consumers ask for a capability ("detect", "segment", "pose"), never a model:

    handle = broker.request("detect")
    boxes = handle(image)                  # the capability's canonical shape
    broker.provide("detect", "yolo11", loader=..., transform=...)

Modules provide models for capabilities; the user picks which provider serves
each one. A provider's transform turns its native output into the contract's
canonical shape (contracts: model_contracts.py). No ML imports here.

A provider runs one call at a time: background sweeps and foreground requests
share its cached model across worker threads, and many native runtimes (TFLite
interpreters, MediaPipe graphs, Ultralytics predictors, cv2.dnn nets) crash the
process - a segfault, no Python error - when two threads call the same
instance. Different providers still run in parallel; providers on a remote
backend (`resource`) aren't serialized.
"""

import threading
import contextlib
import logging
import time
from concurrent import futures as _futures

import model_registry
from modules.threading import thread_manager

# "fg" (button / pipeline) or "bg" (background sweep), set while request() binds,
# so a loader reading variant() gets the pick of the run it serves.
_ROLE = threading.local()

# fn(*registry_keys) -> context manager that pins those models resident for the
# duration of a call (model_registry.lease); None until the app wires it. Without
# it a budget eviction triggered by another load can unload a model mid-forward.
_LEASE = None


# Availability probes for listings (the Models tab, pickers): every provider's
# available() runs in parallel on this pool, off the broker lock, and a listing
# waits at most PROBE_BUDGET_S for them. A probe still running then is shown with
# its last answer (or as available, "checking") - one slow probe (a model load,
# a download, a network check) must not hold the settings menu hostage.
_PROBE_POOL = thread_manager.executor(8, "probe")
PROBE_BUDGET_S = 1.5
PROBE_WARN_S = 2.0
_log = logging.getLogger("cim.models")
# set while a listing builds: available() / reason() read the probe results
_QUICK = threading.local()


def set_lease_hook(fn):
    """! @brief Install the registry lease used around every model call."""
    global _LEASE
    _LEASE = fn


def _leased(model, keys=()):
    """! @brief A context holding a model's registry entries resident, or a no-op.
    @param keys  what its loader acquired, for a handle without a registry_key."""
    key = getattr(model, "registry_key", None)
    keys = set(keys) | ({key} if key else set())
    if _LEASE is None or not keys:
        return contextlib.nullcontext()
    try:
        return _LEASE(*keys)
    except Exception:
        return contextlib.nullcontext()


def _interactive(role, resource):
    """! @brief A context marking a call a request waits for: background work yields to it."""
    tm = getattr(broker, "thread_manager", None)
    if role != "fg" or tm is None or not tm.interactive():
        return contextlib.nullcontext()
    return tm.foreground_use(resource)


class BrokerError(Exception):
    """! @brief Base of broker errors."""


class NoProviderError(BrokerError):
    """! @brief No usable provider for a capability; consumers catch it and degrade.
    `reason`: unknown_capability | no_providers | selected_unavailable | none_available.
    """
    def __init__(self, capability, reason, message):
        super().__init__(message)
        self.capability = capability
        self.reason = reason


class Guarded:
    """! @brief A model handle whose calls (and .batch) hold `lock`; every other
    attribute is the model's own."""

    def __init__(self, model, lock, keys=()):
        object.__setattr__(self, "_model", model)
        object.__setattr__(self, "_lock", lock)
        object.__setattr__(self, "_keys", keys)
        if hasattr(model, "batch"):
            def batch(*args, **kwargs):
                with lock, _leased(model, keys):
                    return model.batch(*args, **kwargs)
            object.__setattr__(self, "batch", batch)

    def __call__(self, *args, **kwargs):
        with self._lock, _leased(self._model, self._keys):
            return self._model(*args, **kwargs)

    def __getattr__(self, name):
        return getattr(self._model, name)


class Capability:
    """! @brief A named slot with a canonical input / output contract."""
    def __init__(self, cap_id, *, summary, input, output, owner, label=None,
                 hidden=False, background=False, group=None, media="image", kind="model"):
        self.id = cap_id
        # "model": pick one model; "pipeline": runs the other capabilities of its group
        # in order (the Models tab draws it as the group's head, not as one more model)
        self.kind = kind or "model"
        # what it runs on ("image", "audio", "video", "text"): the wording of its
        # "run in the background on every ..." switch
        self.media = media or "image"
        # a picker subsection it is listed in ("people"), None = the main list
        self.group = group or None
        self.label = label or cap_id  # picker heading
        self.hidden = bool(hidden)  # kept out of the picker
        # output is region-shaped and useful unprompted: offer "run on every <media>"
        self.background = bool(background)
        self.summary = summary
        self.input = input
        self.output = output
        self.owner = owner  # declaring module ('core' for built-ins)

    def contract(self):
        return {"input": self.input, "output": self.output}

    def as_dict(self):
        return {"id": self.id, "label": self.label, "hidden": self.hidden,
                "background": self.background, "summary": self.summary, "group": self.group,
                "media": self.media, "kind": self.kind,
                "input": self.input, "output": self.output, "owner": self.owner}


class Provider:
    """! @brief One module's model registered for one capability."""
    def __init__(self, cap_id, provider_id, *, label, loader, transform=None,
                 available=None, reason="", cost_mb=0, gpu=False, module_id=None,
                 handles=None, family=None, sizes=None, types=None, settings=None,
                 classes=None, prompted=False, note="", speed="", supports_conf=None,
                 resource=None, concurrency=1):
        self.capability = cap_id
        # providers on the same external backend share its parallel budget
        # (concurrency: int or callable); None = local, no cap
        self.resource = resource
        self.concurrency = concurrency
        # note: shown under the picker; speed: fast | balanced | accurate
        self.note = note or ""
        self.speed = speed or ""
        # the handle accepts conf=0..1 (default for region capabilities)
        self.supports_conf = (cap_id.split(".")[0] in ("detect", "segment", "pose")
                              if supports_conf is None else bool(supports_conf))
        # needs a text prompt: foreground only
        self.prompted = bool(prompted)
        # fn() -> class names the model emits, for the background whitelist
        self._classes = classes
        self.id = provider_id  # unique within the capability
        self.label = label
        # variant axes for the picker: sizes, types [{value, label}], extra settings widgets
        self.family = family or label
        self.sizes = list(sizes or [])
        self.types = [t if isinstance(t, dict) else {"value": t, "label": t}
                      for t in (types or [])]
        self.settings = list(settings or [])
        self._loader = loader  # fn() -> raw model handle (cached upstream)
        self._transform = transform  # raw output -> canonical output
        self._available = available  # fn() -> bool; None = always available
        self._reason = reason  # why unavailable, for the UI
        self.cost_mb = cost_mb
        self.gpu = gpu
        self.module_id = module_id
        # fn(model_path) -> bool, for path-parameterised capabilities ('box')
        self._handles = handles
        # one call at a time into this provider's models (see the module note)
        self._call_lock = threading.RLock()
        # availability probe for listings (see _PROBE_POOL): running future, last answer
        self._probe_fut = None
        self._probe_last = None

    def classes(self):
        if self._classes is None:
            return []
        try:
            return [str(c) for c in (self._classes() or [])]
        except Exception:
            return []

    def handles(self, model_path):
        if self._handles is None:
            return False
        try:
            return bool(self._handles(model_path))
        except Exception:
            return False

    def _available_now(self):
        """! @brief Run the module's availability check (no caching)."""
        if self._available is None:
            return True
        try:
            return bool(self._available())
        except Exception:
            return False

    def _reason_now(self):
        """! @brief The module's unavailability reason, evaluated now."""
        r = self._reason
        if callable(r):  # say what actually went wrong
            try:
                r = r()
            except Exception:
                r = ""
        return r or "unavailable"

    def _probe(self):
        """! @brief One full probe: (available, reason) - kept as the last answer. A probe
        slower than PROBE_WARN_S is logged by name: probes should read imports,
        files and settings only, and a slow one is a bug in its module."""
        t = time.monotonic()
        ok = self._available_now()
        res = (ok, "" if ok else self._reason_now())
        self._probe_last = res
        dt = time.monotonic() - t
        if dt > PROBE_WARN_S:
            _log.warning("availability probe of %s took %.1fs (it should load / fetch nothing)",
                         self.key, dt)
        return res

    def probe_async(self):
        """! @brief Start a probe on the pool unless one is already running.
        @return its future, or None for a provider with no check."""
        if self._available is None:
            return None
        f = self._probe_fut
        if f is None or f.done():
            f = self._probe_fut = _PROBE_POOL.submit(self._probe)
        return f

    def checking(self):
        """! @brief A probe is still running (a listing shows its last answer)."""
        f = self._probe_fut
        return bool(f is not None and not f.done())

    def _quick(self):
        """! @brief (available, reason) for a listing without waiting: the finished probe,
        else the last answer, else optimistic while the first probe runs."""
        f = self._probe_fut
        if f is not None and f.done():
            try:
                return f.result()
            except Exception:
                return (False, "availability check failed")
        return self._probe_last or (True, "")

    def available(self):
        if self._available is None:
            return True
        if getattr(_QUICK, "on", False):
            return self._quick()[0]
        f = self._probe_fut
        if f is not None and not f.done():      # one already running: share it
            try:
                return f.result()[0]
            except Exception:
                return False
        return self._available_now()

    def reason(self):
        if getattr(_QUICK, "on", False):
            return "" if self._available is None else self._quick()[1]
        if self.available():
            return ""
        return self._reason_now()

    @property
    def key(self):
        return f"{self.capability}:{self.id}"

    def limit(self):
        """! @brief Parallel budget of this provider's resource (at least 1)."""
        try:
            c = self.concurrency() if callable(self.concurrency) else self.concurrency
            return max(1, int(c or 1))
        except Exception:
            return 1

    def as_dict(self):
        return {"id": self.id, "label": self.label, "family": self.family,
                "sizes": self.sizes, "types": self.types,
                "has_classes": self._classes is not None,
                "prompted": self.prompted, "note": self.note, "speed": self.speed,
                "supports_conf": self.supports_conf,
                "settings": [dict(f) for f in self.settings],
                "available": self.available(), "reason": self.reason(),
                "checking": self.checking(),
                "cost_mb": self.cost_mb, "gpu": self.gpu,
                "module_id": self.module_id}

    def bind(self):
        """! @brief A callable that runs the model and returns the canonical shape.
        Cheap to call per request: loaders cache in model_registry.
        """
        with model_registry.track() as keys:
            model = self._loader()
        if model is None:
            raise RuntimeError(f"{self.capability}:{self.id} has no model to run "
                               f"(its loader returned None)")
        transform = self._transform
        lock = None if self.resource is not None else self._call_lock
        role = getattr(_ROLE, "value", None) or "fg"
        resource = self.resource or ("gpu" if self.gpu else "cpu")

        @contextlib.contextmanager
        def use():
            """! @brief The provider's own model, held for the block as for one call."""
            with _interactive(role, resource), (lock or contextlib.nullcontext()), _leased(model, keys):
                yield model

        def run(*args, **kwargs):
            with use():
                raw = model(*args, **kwargs) if callable(model) else model
            return transform(raw, *args, **kwargs) if transform else raw
        run.use = use
        run.model = model  # raw handle, for callers that need it
        run.provider = self
        # keep a provider's extra entry points (batch, model_path, registry_key)
        for k in ("model_path", "registry_key"):
            if hasattr(model, k):
                setattr(run, k, getattr(model, k))
        if hasattr(model, "batch"):
            run.batch = model.batch if lock is None else Guarded(model, lock, keys).batch
        return run

    def guard(self, model, keys=()):
        """! @brief `model` with its calls serialized (see the module note), or as is for a
        remote backend or no model.
        @param keys  the registry keys it runs on."""
        if model is None or self.resource is not None:
            return model
        return Guarded(model, self._call_lock, keys)


class ModelBroker:
    """! @brief Capabilities, their providers and the user's pick per capability."""

    def __init__(self):
        self._lock = threading.RLock()
        self._caps = {}  # cap_id -> Capability
        self._providers = {}  # cap_id -> {provider_id -> Provider}
        self._selection = {}  # cap_id -> provider_id
        self._variant = {}  # cap_id -> {"size", "type", ...}
        # cap_id -> {"provider", "size", "type"} for the background sweep; absent = same as foreground
        self._bg = {}
        self._on_select = []  # fn(cap_id) after a selection change
        self._current_module = None  # set by the loader while a module registers

    def declare(self, cap_id, *, summary, input, output, owner=None, label=None,
                hidden=False, background=False, group=None, media="image", kind="model"):
        """! @brief Declare a capability contract; the first declarer owns it.
        @throws ValueError when a re-declaration's contract differs.
        """
        owner = owner or self._current_module or "core"
        with self._lock:
            existing = self._caps.get(cap_id)
            if existing is not None:
                if (existing.input, existing.output) != (input, output):
                    raise BrokerError(
                        f"capability '{cap_id}' already declared by "
                        f"'{existing.owner}' with a different contract")
                if group and not existing.group:
                    existing.group = group
                return existing
            cap = Capability(cap_id, summary=summary, input=input,
                             output=output, owner=owner, label=label,
                             hidden=hidden, background=background, group=group, media=media,
                             kind=kind)
            self._caps[cap_id] = cap
            self._providers.setdefault(cap_id, {})
            return cap

    def has_capability(self, cap_id):
        return cap_id in self._caps

    def provide(self, cap_id, provider_id, *, label, loader, transform=None,
                available=None, reason="", cost_mb=0, gpu=False, handles=None,
                family=None, sizes=None, types=None, settings=None, classes=None,
                prompted=False, note="", speed="", supports_conf=None,
                resource=None, concurrency=1, module_id=None):
        """! @brief Register (or replace) a provider for a capability. An undeclared
        capability is declared with a generic contract owned by the module.
        """
        module_id = module_id or self._current_module
        with self._lock:
            if cap_id not in self._caps:
                self._caps[cap_id] = Capability(
                    cap_id, summary=f"Module-defined capability '{cap_id}'.",
                    input="see the providing module", output="see the providing module",
                    owner=module_id or "module",
                    label=cap_id.replace(".", " | ").replace("_", " ").title())
                self._providers.setdefault(cap_id, {})
            p = Provider(cap_id, provider_id, label=label, loader=loader,
                         transform=transform, available=available, reason=reason,
                         cost_mb=cost_mb, gpu=gpu,
                         module_id=module_id, handles=handles,
                         family=family, sizes=sizes, types=types, settings=settings,
                         classes=classes, prompted=prompted, note=note, speed=speed,
                         supports_conf=supports_conf,
                resource=resource, concurrency=concurrency)
            self._providers[cap_id][provider_id] = p
            tm = getattr(self, "thread_manager", None)
            if tm is not None:  # tell the thread manager what it runs on and how many at once
                tm.register_model(p.key, gpu=gpu, resource=resource, concurrency=concurrency,
                                  cost_mb=cost_mb)
            return p

    def select(self, cap_id, provider_id, size=None, type=None,
               background=None, classes=None, bg=None, conf=None):
        """! @brief Pick the provider (and size / type) of a capability. An unavailable
        provider may be picked; an undeclared size / type falls back to the first.
        @param bg  {"provider", "size", "type"} for a separate background model.
        @return (ok, error).
        """
        with self._lock:
            if cap_id not in self._caps:
                return False, "unknown capability"
            p = self._providers.get(cap_id, {}).get(provider_id)
            if p is None:
                return False, "unknown provider"
            self._selection[cap_id] = provider_id
            v = {}
            if size in p.sizes:
                v["size"] = size
            if type in [t["value"] for t in p.types]:
                v["type"] = type
            if background is not None and self._caps[cap_id].background:
                v["background"] = bool(background)
            if classes is not None:
                v["classes"] = [str(c) for c in classes]
            if conf is not None:
                try:
                    v["conf"] = max(0.0, min(1.0, float(conf)))
                except (TypeError, ValueError):
                    pass
            self._variant[cap_id] = v
            bp = (bg or {}).get("provider") if isinstance(bg, dict) else None
            pb = self._providers[cap_id].get(bp) if bp else None
            if pb is None or pb.prompted:  # a prompted model can't run unprompted
                self._bg.pop(cap_id, None)
            else:
                b = {"provider": bp}
                if bg.get("size") in pb.sizes:
                    b["size"] = bg["size"]
                if bg.get("type") in [t["value"] for t in pb.types]:
                    b["type"] = bg["type"]
                self._bg[cap_id] = b
        for fn in list(self._on_select):
            try:
                fn(cap_id)
            except Exception:
                pass
        return True, None

    def on_select(self, fn):
        """! @brief Run fn(cap_id) after every selection change."""
        self._on_select.append(fn)

    def selected_id(self, cap_id, role=None):
        """! @brief The picked provider id (role "bg": the background pick when set).
        Default: the first available unprompted provider, else the first registered.
        """
        with self._lock:
            # While binding, answer with the provider being bound so request(cap, provider=X)
            # gets X's own size / type.
            bound = getattr(_ROLE, "binding", None)
            if bound and bound[0] == cap_id:
                return bound[1]
            role = role or getattr(_ROLE, "value", None)
            if role == "bg" and cap_id in self._bg:
                return self._bg[cap_id]["provider"]
            sel = self._selection.get(cap_id)
            provs = self._providers.get(cap_id, {})
            if sel and sel in provs:
                return sel
            # default: an available unprompted provider (a vision LLM is never a sensible default)
            for pid, p in provs.items():
                if p.available() and not p.prompted:
                    return pid
            for pid, p in provs.items():
                if p.available():
                    return pid
            return next(iter(provs), None)

    def variant(self, cap_id, role=None, provider=None):
        """! @brief {"size", "type", "background", "classes"} in effect: the user's choice when
        the provider declares it, else its first option.
        @param role      "bg" for the background model.
        @param provider  resolve against this provider instead of the picked one.
        """
        with self._lock:
            role = role or getattr(_ROLE, "value", None)
            pid = provider or self.selected_id(cap_id, role)
            p = self._providers.get(cap_id, {}).get(pid)
            v = self._variant.get(cap_id, {})
            if role == "bg" and cap_id in self._bg:
                v = {**v, **self._bg[cap_id]}
            if p is None:
                base = self._variant.get(cap_id, {})
                return {"size": None, "type": None, "background": False, "classes": [],
                        "conf": float(base.get("conf", 0.25))}
            size = v.get("size") if v.get("size") in p.sizes else (p.sizes[0] if p.sizes else None)
            tvals = [t["value"] for t in p.types]
            typ = v.get("type") if v.get("type") in tvals else (tvals[0] if tvals else None)
            base = self._variant.get(cap_id, {})
            return {"size": size, "type": typ,
                    "background": bool(base.get("background")),
                    "classes": list(base.get("classes") or []),
                    "conf": float(base.get("conf", 0.25))}

    def provider_for(self, cap_id, role="fg"):
        """! @brief The picked Provider (role "bg": the background pick), or None."""
        with self._lock:
            return self._providers.get(cap_id, {}).get(self.selected_id(cap_id, role))

    def background_capabilities(self):
        """! @brief Capabilities with background run on and an unprompted background provider."""
        with self._lock:
            out = []
            for c, cap in self._caps.items():
                if not (cap.background and self._variant.get(c, {}).get("background")):
                    continue
                p = self._providers.get(c, {}).get(self.selected_id(c, "bg"))
                if p is not None and not p.prompted:
                    out.append(c)
            return out

    def provider_classes(self, cap_id):
        """! @brief Class names the background provider emits ([] when unknown)."""
        with self._lock:
            p = self._providers.get(cap_id, {}).get(self.selected_id(cap_id, "bg"))
        return p.classes() if p else []

    def init_selection(self, persisted):
        """! @brief Load saved picks ({cap: provider} or {cap: {provider, size, type}});
        unknown capabilities and providers are dropped.
        @return the cleaned map to save back.
        """
        persisted = persisted or {}
        with self._lock:
            self._selection, self._variant, self._bg = {}, {}, {}
            for cap_id, v in persisted.items():
                if isinstance(v, str):
                    v = {"provider": v}
                if not isinstance(v, dict):
                    continue
                self.select(cap_id, v.get("provider"), v.get("size"), v.get("type"),
                            v.get("background"), v.get("classes"), v.get("bg"),
                            v.get("conf"))
            return self.current_selection()

    def current_selection(self):
        """! @brief The explicit picks to save: {cap_id: {provider, size, type}}."""
        with self._lock:
            return {c: {"provider": pid, **self._variant.get(c, {}),
                        **({"bg": self._bg[c]} if c in self._bg else {})}
                    for c, pid in self._selection.items()}

    def request(self, cap_id, role="fg", provider=None):
        """! @brief A ready handle for a capability's picked provider.
        @param role      "bg" serves the background sweep.
        @param provider  use this provider instead of the pick.
        @throws NoProviderError (unknown_capability, no_providers,
                selected_unavailable, none_available).
        """
        # Resolve under the lock, load outside it: a slow model load must not stall
        # status() (the Models tab). model_registry has its own per-key load lock.
        with self._lock:
            if cap_id not in self._caps:
                raise NoProviderError(cap_id, "unknown_capability",
                    f"no such capability '{cap_id}'")
            provs = self._providers.get(cap_id, {})
            if not provs:
                raise NoProviderError(cap_id, "no_providers",
                    f"no model is registered for '{cap_id}'")
            sel = provider or (self._bg[cap_id]["provider"] if role == "bg" and cap_id in self._bg
                               else self._selection.get(cap_id))
            if sel and sel in provs:
                p = provs[sel]
                if not p.available():
                    raise NoProviderError(cap_id, "selected_unavailable",
                        f"selected model '{p.label}' for '{cap_id}' is "
                        f"unavailable: {p.reason()}")
            else:
                p = provs.get(self.selected_id(cap_id, role))
                if p is None or not p.available():
                    raise NoProviderError(cap_id, "none_available",
                        f"no available model for '{cap_id}'")
        prev = getattr(_ROLE, "value", None)
        prev_bind = getattr(_ROLE, "binding", None)
        _ROLE.value = role  # loaders resolve variant() for this run
        _ROLE.binding = (cap_id, p.id)
        try:
            return p.bind()
        finally:
            _ROLE.value = prev
            _ROLE.binding = prev_bind

    def using(self, cap_id, provider=None, role="fg"):
        """! @brief A context that yields a provider's own model, for work beyond the plain call
        (encode once and compare many, another head of the same network): one user at a time,
        kept loaded, counted like a call.
        @throws NoProviderError as request()."""
        return self.request(cap_id, role, provider).use()

    def detector_for(self, cap_id, model_path):
        """! @brief A detect handle for `model_path` from the provider that handles it (the
        picked provider preferred).
        @return the handle, or None when nothing handles the path.
        """
        with self._lock:
            provs = self._providers.get(cap_id, {})
            if not provs:
                return None
            sel = self._selection.get(cap_id)
            order = ([provs[sel]] if sel and sel in provs else []) + \
                    [p for pid, p in provs.items() if pid != sel]
            for p in order:
                if p.available() and p.handles(model_path):
                    # the loader's own function (so .batch survives), serialized
                    # like every other handle: the box consumers (faces, persons,
                    # panels, video) run from several worker threads at once.
                    try:
                        with model_registry.track() as keys:
                            model = p._loader()
                        return p.guard(model, keys)
                    except Exception:
                        return None
        return None

    def peek(self, cap_id, role="fg"):
        """! @brief The handle request() would give, but only when its model is already
        loaded: never loads or downloads one (model_registry.no_load). For status checks
        ("is text search ready?"), which must not start a model nobody asked for.
        @return the handle, or None (nothing picked / available, or not loaded yet)."""
        try:
            with model_registry.no_load():
                return self.request(cap_id, role)
        except Exception:
            return None

    def try_request(self, cap_id):
        """! @brief request(), but None instead of raising."""
        try:
            return self.request(cap_id)
        except NoProviderError:
            return None

    @contextlib.contextmanager
    def _listing(self, cap_ids=None):
        """! @brief Probe the providers in parallel, off the lock, for at most
        PROBE_BUDGET_S, then let available() / reason() read the results (a probe
        still running keeps its last answer and shows as `checking`)."""
        with self._lock:
            provs = [p for c, d in self._providers.items()
                     if cap_ids is None or c in cap_ids for p in d.values()]
        futs = [f for f in (p.probe_async() for p in provs) if f is not None]
        if futs:
            _futures.wait(futs, timeout=PROBE_BUDGET_S)
        prev = getattr(_QUICK, "on", False)
        _QUICK.on = True
        try:
            yield
        finally:
            _QUICK.on = prev

    def providers_for(self, cap_id, quick=False):
        """! @brief The providers of one capability as dicts; quick=True for a listing
        (probes in parallel with a time budget, see _listing)."""
        with (self._listing([cap_id]) if quick else contextlib.nullcontext()), self._lock:
            return [p.as_dict() for p in self._providers.get(cap_id, {}).values()]

    def status(self):
        """! @brief Every capability with its providers and picks. Availability comes from
        parallel, time-boxed probes (see _listing): a slow probe can't stall it."""
        with self._listing(), self._lock:
            out = []
            for cap_id, cap in self._caps.items():
                out.append({
                    **cap.as_dict(),
                    "selected": self.selected_id(cap_id, "fg"),
                    "variant": self.variant(cap_id, "fg"),
                    # background pick, or None (= foreground)
                    "bg": ({"provider": self._bg[cap_id]["provider"],
                            **{k: v for k, v in self.variant(cap_id, "bg").items()
                               if k in ("size", "type")}}
                           if cap_id in self._bg else None),
                    "providers": [p.as_dict()
                                  for p in self._providers.get(cap_id, {}).values()],
                })
            return out


broker = ModelBroker()