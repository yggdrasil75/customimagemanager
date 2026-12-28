"""! @file
@brief Model files, accelerator detection (CUDA / ROCm / CPU, ONNX providers) and
the registry that shares VRAM and RAM between the loaded models: room is made before a
load, by unloading what was used longest ago."""
import logging
import os
import gc
import threading
import contextlib
import time
import sys
import glob as _g

from common import wait_for_space

_TORCH_IMPORT_ERROR = ""
try:
    import torch
except Exception as _e:
    torch = None
    _TORCH_IMPORT_ERROR = str(_e)
try:
    import onnxruntime as ort
except Exception:
    ort = None

VRAM_BUDGET_FRAC = 0.85
## @brief Memory kept free of idle models for a running model's activations (MB, at least).
WORK_MIN_MB = 384
## @brief ... and as a share of the largest loaded model.
WORK_FRAC = 0.5
## @brief How long a load waits for models in use elsewhere before it goes over the budget.
ROOM_WAIT_SECONDS = 20.0
## @brief A model used by a request this recently is unloaded after the others.
FOREGROUND_KEEP_SECONDS = 300.0


def _detected_vram_mb():
    if torch is None:
        return 0.0
    try:
        if not torch.cuda.is_available():
            return 0.0
        return torch.cuda.get_device_properties(0).total_memory / (1024 * 1024)
    except Exception:
        return 0.0


def _used_vram_mb():
    """! @brief VRAM in use on the card by anyone, less what torch only caches; 0 when unknown."""
    try:
        free, total = torch.cuda.mem_get_info(0)
        cached = torch.cuda.memory_reserved(0) - torch.cuda.memory_allocated(0)
        return max(0.0, (total - free - cached) / (1024 * 1024))
    except Exception:
        return 0.0


def _is_oom(error):
    """! @brief True when a load failed for lack of memory (torch, onnxruntime, Python)."""
    text = str(error).lower()
    return isinstance(error, MemoryError) or "out of memory" in text or "failed to allocate memory" in text


def _system_ram_mb():
    if psutil is not None:
        try:
            return psutil.virtual_memory().total / (1024 * 1024)
        except Exception:
            pass
    try:
        pages = os.sysconf("SC_PHYS_PAGES")
        return pages * (os.sysconf("SC_PAGE_SIZE") / (1024 * 1024))
    except Exception:
        return 0.0

try:
    import psutil
except Exception:
    psutil = None

MODELS_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "models")

def model_dir(backend, chore):
    """! @brief models/<backend>/<chore>/, created on first use.
    @param chore  capability id without dots (detect, detectobb, segment, pose, ...).
    """
    d = os.path.join(MODELS_DIR, backend, str(chore).replace(".", ""))
    os.makedirs(d, exist_ok=True)
    return d

def list_weights(backend, chore, exts=(".pt", ".pth")):
    """! @brief Weight files under models/<backend>/<chore>/."""
    d = model_dir(backend, chore)
    return sorted(os.path.join(d, f) for f in os.listdir(d)
                  if f.lower().endswith(tuple(exts)))

def _model_device(model):
    if model is None:
        return None
    try:
        d = getattr(model, "device", None)
        if d is not None:
            return str(d)
    except Exception:
        pass
    for obj in (model, getattr(model, "model", None)):
        if obj is None:
            continue
        try:
            params = obj.parameters()
            first = next(params, None)
            if first is not None:
                return str(first.device)
        except Exception:
            continue
    return None


_PINNED = {"TORCH_HOME": "torch", "HF_HOME": "huggingface", "ORT_MIGRAPHX_MODEL_CACHE_PATH": "migraphx"}


def pin_cache_dir():
    """! @brief Point each library cache at MODELS_DIR/<sub> unless the user set it.
    @return {variable: effective path}.
    """
    out = {}
    for var, sub in _PINNED.items():
        if not os.environ.get(var):
            try:
                d = os.path.join(MODELS_DIR, sub)
                os.makedirs(d, exist_ok=True)
                os.environ[var] = d
            except Exception:
                pass
        out[var] = os.environ.get(var)
    return out

pin_cache_dir()

def _torch_hip_version():
    if torch is None:
        return None
    try:
        return getattr(getattr(torch, "version", None), "hip", None)
    except Exception:
        return None


def _detect_backend():
    if torch is not None:
        try:
            if torch.cuda.is_available():
                if _torch_hip_version():
                    return "rocm"
                return "cuda"
        except Exception:
            pass
    return "cpu"


def backend_reason():
    """! @brief Which branch of the backend detection fired (every CPU fallback looks alike otherwise)."""
    if torch is None:
        return f"CPU: torch did not import ({_TORCH_IMPORT_ERROR or 'unknown'})"
    try:
        if not torch.cuda.is_available():
            hip = _torch_hip_version()
            return ("CPU: torch.cuda.is_available()=False, "
                    + (f"torch is a ROCm build (HIP {hip}) so the runtime isn't "
                       "seeing the GPU" if hip else
                       "torch is NOT a ROCm build (no HIP) - wrong wheel for this image"))
    except Exception as e:
        return f"CPU: probing torch.cuda failed ({type(e).__name__}: {e})"
    hip = _torch_hip_version()
    try:
        name = torch.cuda.get_device_name(0)
    except Exception:
        name = "?"
    return f"{'ROCm' if hip else 'CUDA'}: {name}"


def log_backend(log):
    """! @brief Log everything that decides GPU vs CPU, once at startup, from inside
    the real process (a shell probe can see a different environment).
    """
    cpu = backend() == "cpu"
    emit = log.error if cpu else log.info
    emit("gpu: %s (%s)", "running on CPU" if cpu else f"backend={backend()}",
         backend_reason())
    for k in ("HIP_VISIBLE_DEVICES", "ROCR_VISIBLE_DEVICES",
              "HSA_OVERRIDE_GFX_VERSION", "CUDA_VISIBLE_DEVICES"):
        v = os.environ.get(k)
        if v:
            emit("gpu: env %s=%s", k, v)
    try:
        def _acc(p):
            return "ok" if os.access(p, os.R_OK | os.W_OK) else "PERMISSION DENIED"
        kfd = "/dev/kfd"
        emit("gpu: %s exists=%s access=%s", kfd, os.path.exists(kfd),
             _acc(kfd) if os.path.exists(kfd) else "n/a")
        for p in sorted(_g.glob("/dev/dri/renderD*")):
            emit("gpu: %s access=%s", p, _acc(p))
        try:
            st = os.stat(kfd)
            emit("gpu: %s owner uid=%s gid=%s mode=%o",
                 kfd, st.st_uid, st.st_gid, st.st_mode & 0o777)
        except Exception:
            pass
        emit("gpu: process uid=%s gid=%s groups=%s",
             os.getuid(), os.getgid(), sorted(os.getgroups()))
        for nd in sorted(_g.glob("/sys/class/kfd/kfd/topology/nodes/*/properties")):
            try:
                props = dict(
                    ln.split(None, 1) for ln in open(nd).read().splitlines()
                    if len(ln.split(None, 1)) == 2)
                gfx = props.get("gfx_target_version", "0").strip()
                simd = props.get("simd_count", "0").strip()
                if gfx != "0" and simd != "0":
                    g = int(gfx)
                    maj, mnr, stp = g // 10000, (g // 100) % 100, g % 100
                    emit("gpu: kfd agent %s = gfx%d%x%x (HSA_OVERRIDE_GFX_VERSION=%d.%d.%d) simd_count=%s",
                         nd.split("/")[-2], maj, mnr, stp, maj, mnr, stp, simd)
            except Exception:
                continue
    except Exception:
        pass
    if torch is None:
        emit("gpu: torch not importable (%s)", _TORCH_IMPORT_ERROR or "unknown")
        return
    try:
        emit("gpu: torch=%s hip=%s cuda.is_available=%s device_count=%s",
                 torch.__version__, getattr(torch.version, "hip", None),
                 torch.cuda.is_available(), torch.cuda.device_count())
    except Exception as e:
        emit("gpu: torch probe failed (%s: %s)", type(e).__name__, e)
    try:
        if ort is None:
            raise ImportError("onnxruntime is not installed")
        provs = ort.get_available_providers()
        want = {"cuda": "CUDAExecutionProvider", "rocm": "MIGraphXExecutionProvider"}.get(backend())
        emit("gpu: onnxruntime=%s providers=%s", ort.__version__, provs)
        if want and want not in provs:
            log.error("gpu: onnxruntime is missing %s on a %s backend - face "
                      "detection will run on CPU (~100x slower). Install the GPU "
                      "onnxruntime build for this backend.", want, backend())
    except Exception as e:
        emit("gpu: onnxruntime probe failed (%s: %s)", type(e).__name__, e)


_BACKEND = None
_DEVICE = None

def backend():
    """! @brief The accelerator vendor, decided once: "cuda", "rocm" or "cpu".
    For the torch device string use device().
    """
    global _BACKEND
    if _BACKEND is None:
        _BACKEND = _detect_backend()
    return _BACKEND

def device():
    global _DEVICE
    if _DEVICE is None:
        _DEVICE = "cuda" if backend() in ("cuda", "rocm") else "cpu"
    return _DEVICE

def on_gpu():
    """! @brief True when a GPU (CUDA or ROCm) was chosen."""
    return device() == "cuda"

_DEVICES = None

def available_devices():
    """! @brief Devices for the UI's device picker, [{value, label}], cached once:
    CPU first, then each GPU by index, then MPS when available.
    """
    global _DEVICES
    if _DEVICES is not None:
        return _DEVICES
    devs = [{"value": "-1", "label": "CPU"}]
    if torch is not None:
        try:
            if torch.cuda.is_available():
                for i in range(torch.cuda.device_count()):
                    try:
                        nm = torch.cuda.get_device_name(i)
                    except Exception:
                        nm = f"GPU {i}"
                    devs.append({"value": str(i), "label": f"GPU {i} - {nm}"})
            mps = getattr(torch.backends, "mps", None)
            if mps is not None and mps.is_available() and mps.is_built():
                devs.append({"value": "mps", "label": "MPS (Apple)"})
        except Exception:
            pass
    _DEVICES = devs
    return _DEVICES

def onnx_providers():
    """! @brief ONNX Runtime providers for this backend, preferred first, ending in CPU.
    Filtered to what the installed onnxruntime offers when it imports cheaply.
    Pass this to any InferenceSession instead of hardcoding CUDA.
    """
    b = backend()
    if b == "rocm":
        pref = ["MIGraphXExecutionProvider", "CPUExecutionProvider"]
    elif b == "cuda":
        pref = ["CUDAExecutionProvider", "CPUExecutionProvider"]
    else:
        return ["CPUExecutionProvider"]
    try:
        avail = set(ort.get_available_providers())
        filtered = [p for p in pref if p in avail]
        if "CPUExecutionProvider" not in filtered:
            filtered.append("CPUExecutionProvider")
        return filtered
    except Exception:
        return pref

def onnx_provider():
    """! @brief The single provider name every ONNX model here runs on (first of
    onnx_providers()), for libraries that take one name.
    """
    return onnx_providers()[0]


_ONNX_STD = {"installed": False}


def _usable_cpus():
    """! @brief The CPUs this process may run on (a container's cpuset, taskset,
    systemd AllowedCPUs), not every CPU in the machine."""
    try:
        return max(1, len(os.sched_getaffinity(0)))
    except (AttributeError, OSError):
        return max(1, os.cpu_count() or 1)


def standardize_onnx(log=None):
    """! @brief Wrap InferenceSession once so a request for a provider this wheel lacks
    (rtmlib asks for ROCm on a MIGraphX build and drops to CPU) gets the app's
    list instead. Satisfiable requests pass untouched; idempotent.
    """
    if _ONNX_STD["installed"]:
        return True
    if ort is None:
        return False
    orig = ort.InferenceSession.__init__
    avail = set(ort.get_available_providers())
    seen = set()

    def _init(self, path_or_bytes, sess_options=None, providers=None, provider_options=None, **kw):
        names = [p if isinstance(p, str) else p[0] for p in (providers or [])]
        missing = [n for n in names if n not in avail]
        if missing:
            std = onnx_providers()
            key = (tuple(names), tuple(std))
            if key not in seen:
                seen.add(key)
                msg = (f"onnx: {', '.join(missing)} not in this onnxruntime build "
                       f"({', '.join(sorted(avail))}); using {std[0]}")
                (log.info if log else lambda m: print(m, file=sys.stderr))(msg)
            providers, provider_options = std, None
        if sess_options is None:
            sess_options = ort.SessionOptions()
        if not sess_options.intra_op_num_threads:
            sess_options.intra_op_num_threads = _usable_cpus()
        return orig(self, path_or_bytes, sess_options, providers, provider_options, **kw)
    ort.InferenceSession.__init__ = _init
    _ONNX_STD["installed"] = True
    return True


def onnx_device_id():
    """! @brief Integer device id for ONNX-style APIs: 0 on a GPU backend, -1 on CPU."""
    return 0 if on_gpu() else -1

def _rss_mb():
    if psutil is not None:
        try:
            return psutil.Process().memory_info().rss / (1024 * 1024)
        except Exception:
            pass
    try:
        with open(f"/proc/{os.getpid()}/statm") as f:
            pages = int(f.read().split()[1])
        return pages * (os.sysconf("SC_PAGE_SIZE") / (1024 * 1024))
    except Exception:
        return 0.0

def _vram_mb():
    if torch is None:
        return 0.0
    try:
        return torch.cuda.memory_allocated() / (1024 * 1024)
    except Exception:
        return 0.0

def _mem_snapshot():
    """! @brief (rss_mb, vram_mb) before a load."""
    return (_rss_mb(), _vram_mb())

def _measure_cost(before, dev):
    """! @brief Memory a load actually used: the VRAM delta on CUDA, else the RSS delta.
    @return MB, or 0 when the delta is noise (the declared estimate then stays).
    """
    rss0, vram0 = before
    on_cuda = dev is not None and str(dev).lower().startswith(("cuda", "gpu"))
    if on_cuda:
        d = _vram_mb() - vram0
        if d > 1.0:
            return d
    d = _rss_mb() - rss0
    return d if d > 1.0 else 0.0

def _file_cost_mb(model_path):
    if not model_path:
        return 0.0
    p = model_path
    if not os.path.isabs(p) and not os.path.dirname(p):
        p = os.path.join(MODELS_DIR, p)
    for cand in (model_path, p, os.path.join(MODELS_DIR, os.path.basename(model_path))):
        try:
            if os.path.isfile(cand):
                return os.path.getsize(cand) / (1024 * 1024)
        except Exception:
            continue
    return 0.0

class ModelRegistry:
    """! @brief Thread-safe cache of heavy models, in two pools: VRAM (gpu models on a card)
    and RAM. A model in use is never unloaded for another; a failed load is cached as None.
    """

    def __init__(self):
        self._lock = threading.RLock()
        self._freed = threading.Condition(self._lock)
        self._entries = {}
        self._seq = 0
        self._pinned = {}
        self._leased = {}
        self._kept = {}
        self._load_locks = {}
        self._mem_hook = None
        self._ram_headroom = None
        self._priority_of = None

    def _load_lock_for(self, key):
        with self._lock:
            lk = self._load_locks.get(key)
            if lk is None:
                lk = self._load_locks[key] = threading.Lock()
            return lk

    def vram_budget_mb(self):
        """! @brief VRAM the models here may fill: a share of the card less everything on it that
        is not one of them (another program, a training). 0 without a GPU, at least 1 with one."""
        total = _detected_vram_mb()
        if total <= 0:
            return 0
        with self._lock:
            ours = sum(e["cost_mb"] for e in self._entries.values()
                       if e["gpu"] and e["model"] is not None)
        return max(1, int(total * VRAM_BUDGET_FRAC - max(0.0, _used_vram_mb() - ours)))

    def register(self, key, loader, unloader=None, cost_mb=0, gpu=False,
                 model_path=None):
        """! @brief Declare a model; acquire() loads it.
        @param cost_mb  estimate used until a load was measured (model_path: its file size).
        """
        est = _file_cost_mb(model_path) if model_path else 0.0
        if est <= 0:
            est = cost_mb
        with self._lock:
            e = self._entries.get(key)
            if e is None:
                self._entries[key] = {
                    "model": None, "loaded": False, "loading": False, "loader": loader,
                    "unloader": unloader, "cost_mb": est, "gpu": gpu,
                    "model_path": model_path, "seq": 0, "err": "", "used": 0.0, "fg_used": 0.0}
            else:
                new_cost = e["cost_mb"] if e.get("measured") else est
                e.update(loader=loader, unloader=unloader,
                         cost_mb=new_cost, gpu=gpu, model_path=model_path)
            return key

    def acquire(self, key):
        """! @brief The model under `key`, loading it first when needed. Inside no_load()
        a model that isn't resident is not loaded: the answer is None."""
        with self._lock:
            e = self._entries.get(key)
            if e is None:
                return None
            if not e["loaded"] and getattr(_NO_LOAD, "on", False):
                return None
            self._pinned[key] = self._pinned.get(key, 0) + 1
        try:
            if not e["loaded"]:
                with self._load_lock_for(key):
                    if not e["loaded"]:
                        self._load(key, e)
            with self._lock:
                self._used_locked(e)
                model = e["model"]
            for tracker in getattr(_TRACK, "stack", ()):
                tracker.add(key)
            self._evict_over_budget(protect=key)
            return model
        finally:
            with self._freed:
                self._count_down(self._pinned, key)
                self._freed.notify_all()

    def _load(self, key, e):
        """! @brief Load one model (holding its load lock): room first, once more after
        unloading every idle model when it ran out of memory."""
        if _file_cost_mb(e.get("model_path")) <= 0:
            wait_for_space(MODELS_DIR)
        self._make_room(key)
        with self._lock:
            e["loading"] = True
        res = self._mem_hook(e["cost_mb"], e["gpu"]) if self._mem_hook else None
        if res is not None:
            res.__enter__()
        built, error = None, None
        try:
            for attempt in range(2):
                before = _mem_snapshot()
                try:
                    built, error = e["loader"](), None
                    break
                except Exception as ex:
                    error = ex
                    if attempt or not _is_oom(ex) or not self._unload_pool(key, e):
                        break
                    ex.__traceback__ = None
            err = f"{type(error).__name__}: {error}" if error is not None else ""
            if error is not None:
                logging.getLogger("access").error(f"model {key} failed to load: {err}", exc_info=error)
            dev = _model_device(built)
            measured = _measure_cost(before, dev) if built is not None else 0.0
            if res is not None:
                if built is None:
                    res.__exit__(None, None, None)
                    res = None
                else:
                    if dev is not None and hasattr(res, "retarget"):
                        res.retarget(dev)
                    if measured > 0 and hasattr(res, "resize"):
                        res.resize(measured)
                    res.settle()
            with self._lock:
                e.update(model=built, err=err, loaded=True)
                if measured > 0:
                    e.update(cost_mb=measured, measured=True)
                if res is not None:
                    e["mem_res"] = res
        finally:
            with self._lock:
                e["loading"] = False

    def _used_locked(self, e):
        """! @brief Mark an entry used now, by a request or by a job."""
        self._seq += 1
        e["seq"] = self._seq
        e["used"] = time.monotonic()
        if self._priority_of is not None and self._priority_of() == 0:
            e["fg_used"] = e["used"]

    @staticmethod
    def _count_down(counts, key):
        n = counts.get(key, 0) - 1
        if n > 0:
            counts[key] = n
        else:
            counts.pop(key, None)

    def error(self, key):
        """! @brief Why the last load of `key` failed ("" when it didn't, or never ran)."""
        with self._lock:
            e = self._entries.get(key)
            return (e or {}).get("err") or ""

    def touch(self, key):
        """! @brief Mark a key most recently used without loading it."""
        with self._lock:
            e = self._entries.get(key)
            if e and e["loaded"]:
                self._used_locked(e)

    def hold(self, *keys):
        """! @brief Pin keys resident until release() (refcounted; prefer lease())."""
        me = threading.get_ident()
        with self._lock:
            for k in keys:
                self._leased.setdefault(k, []).append(me)

    def release(self, *keys):
        """! @brief Undo one hold() per key, then evict anything over budget."""
        me = threading.get_ident()
        with self._freed:
            for k in keys:
                holders = self._leased.get(k) or []
                if holders:
                    holders.remove(me if me in holders else holders[-1])
                if not holders:
                    self._leased.pop(k, None)
                if k in self._entries:
                    self._used_locked(self._entries[k])
            self._freed.notify_all()
        self._evict_over_budget()

    @contextlib.contextmanager
    def lease(self, *keys):
        """! @brief Keep models resident for the block (around a forward pass)."""
        self.hold(*keys)
        try:
            yield
        finally:
            self.release(*keys)

    @contextlib.contextmanager
    def track(self, keep=False):
        """! @brief Collect the keys this thread acquires in the block.
        @param keep  unload these after any other model until the block ends: what a batch
                     job uses for every file stays loaded between two files.
        @return the set of keys, filled as models are acquired."""
        keys = _KeepSet(self) if keep else set()
        stack = _TRACK.stack = getattr(_TRACK, "stack", ()) + (keys,)
        try:
            yield keys
        finally:
            _TRACK.stack = stack[:-1]
            if keep:
                with self._lock:
                    for k in keys:
                        self._count_down(self._kept, k)

    def in_use(self, key):
        """! @brief True while a model is leased or being acquired."""
        with self._lock:
            return key in self._leased or key in self._pinned

    def unload_idle(self, older_than=0.0, gpu=None):
        """! @brief Unload every model not in use.
        @param older_than  only those unused for this many seconds.
        @param gpu         only GPU (True) or CPU (False) models.
        @return the keys unloaded."""
        now, out = time.monotonic(), []
        with self._lock:
            for k, e in list(self._entries.items()):
                if e["model"] is None or self.in_use(k) or k in self._kept or \
                        (gpu is not None and bool(e["gpu"]) != bool(gpu)) or now - e["used"] < older_than:
                    continue
                self._unload_locked(k)
                out.append(k)
        return out

    def unload(self, key):
        """! @brief Free one model (no-op when not loaded)."""
        with self._lock:
            self._unload_locked(key)

    def clear(self, prefix=None):
        """! @brief Free every model, or those whose key starts with `prefix`."""
        with self._lock:
            for k in [k for k in self._entries
                      if prefix is None or str(k).startswith(prefix)]:
                self._unload_locked(k)

    def set_memory_hook(self, hook):
        """! @brief Reserve model memory through the thread manager on load.
        @param hook  fn(cost_mb, gpu) -> context manager with settle(); None disables.
        """
        with self._lock:
            self._mem_hook = hook

    def set_sources(self, ram_headroom=None, priority=None):
        """! @brief Where the registry learns of the rest of the app.
        @param ram_headroom  fn() -> MB of RAM budget left, for models outside VRAM.
        @param priority      fn() -> the calling thread's priority, 0 for a request.
        """
        self._ram_headroom, self._priority_of = ram_headroom, priority

    def details(self):
        """! @brief The loaded models, last used first:
        [{key, cost_mb, gpu, in_use, idle_seconds}]."""
        now = time.monotonic()
        with self._lock:
            rows = [{"key": k, "cost_mb": e["cost_mb"], "gpu": bool(e["gpu"]), "in_use": self.in_use(k),
                     "idle_seconds": max(0.0, now - e["used"])}
                    for k, e in self._entries.items() if e["model"] is not None]
        return sorted(rows, key=lambda r: r["idle_seconds"])

    def status(self):
        """! @brief [(key, loaded, cost_mb, gpu)]."""
        with self._lock:
            return [(k, e["loaded"], e["cost_mb"], e["gpu"])
                    for k, e in self._entries.items()]

    def _unload_locked(self, key):
        e = self._entries.get(key)
        if not e or not e["loaded"]:
            return
        model = e["model"]
        e["model"] = None
        e["loaded"] = False
        res = e.pop("mem_res", None)
        if res is not None:
            try:
                res.__exit__(None, None, None)
            except Exception:
                pass
        if model is None:
            return
        try:
            if e["unloader"]:
                e["unloader"](model)
            else:
                del model
        except Exception:
            pass
        finally:
            gc.collect()
            if torch is not None and e["gpu"]:
                try:
                    torch.cuda.empty_cache()
                except Exception:
                    pass

    def _in_vram(self, e):
        return bool(e["gpu"]) and _detected_vram_mb() > 0

    def _shortfall_locked(self, vram, new=None):
        """! @brief MB to free in a pool for the models it holds, those loading, `new` (an
        entry about to load) and the activations of a running one."""
        if not vram:
            if self._ram_headroom is None:
                return 0.0
            return (new["cost_mb"] if new else 0.0) - self._ram_headroom()
        live = [e["cost_mb"] for e in self._entries.values()
                if e is not new and (e["model"] is not None or e["loading"]) and self._in_vram(e)]
        if new is not None:
            live.append(new["cost_mb"])
        work = max(WORK_MIN_MB, WORK_FRAC * max(live, default=0.0))
        return sum(live) + work - self.vram_budget_mb()

    def _victims_locked(self, vram, protect=None):
        """! @brief The idle models of a pool in the order to unload them: used longest ago
        first, after them those a request just used, last those a running batch keeps."""
        now = time.monotonic()
        idle = [(k in self._kept, bool(e["fg_used"]) and now - e["fg_used"] < FOREGROUND_KEEP_SECONDS,
                 e["seq"], k)
                for k, e in self._entries.items()
                if e["model"] is not None and k != protect and not self.in_use(k)
                and self._in_vram(e) == vram]
        return [t[-1] for t in sorted(idle)]

    def _free_locked(self, vram, new=None, protect=None):
        """! @brief Unload idle models until a pool fits. @return True when it does."""
        need = self._shortfall_locked(vram, new)
        for k in self._victims_locked(vram, protect) if need > 0 else ():
            need -= self._entries[k]["cost_mb"]
            self._unload_locked(k)
            if need <= 0:
                break
        return need <= 0

    def _unload_pool(self, key, e):
        """! @brief Unload every idle model that shares memory with `key`. @return how many."""
        with self._lock:
            victims = self._victims_locked(self._in_vram(e), protect=key)
            for k in victims:
                self._unload_locked(k)
        return len(victims)

    def _make_room(self, key):
        """! @brief Free memory for a model about to load. Waits a while for models other
        threads are using; then it loads anyway, since one model must always run."""
        e = self._entries[key]
        me, end = threading.get_ident(), time.monotonic() + ROOM_WAIT_SECONDS
        with self._freed:
            vram = self._in_vram(e)
            while not self._free_locked(vram, new=e, protect=key):
                others = any(me not in holders for k, holders in self._leased.items()
                             if k in self._entries and self._entries[k]["model"] is not None
                             and self._in_vram(self._entries[k]) == vram)
                left = end - time.monotonic()
                if not others or left <= 0:
                    return
                self._freed.wait(min(left, 1.0))

    def _evict_over_budget(self, protect=None):
        """! @brief Unload idle GPU models while VRAM is over its budget."""
        with self._lock:
            if _detected_vram_mb() > 0:
                self._free_locked(True, protect=protect)


class _KeepSet(set):
    """! @brief The keys of a track(keep=True) block; adding one keeps it."""

    def __init__(self, registry):
        super().__init__()
        self._registry = registry

    def add(self, key):
        if key in self:
            return
        super().add(key)
        with self._registry._lock:
            self._registry._kept[key] = self._registry._kept.get(key, 0) + 1


## @brief .stack: the track() sets open on the current thread.
_TRACK = threading.local()
## @brief Set by no_load() on the current thread.
_NO_LOAD = threading.local()


@contextlib.contextmanager
def no_load():
    """! @brief Within it, this thread's acquire() never loads (nor downloads) a model:
    a status check can ask "is it ready?" through the normal loaders and gets a
    model only when one is already resident."""
    prev = getattr(_NO_LOAD, "on", False)
    _NO_LOAD.on = True
    try:
        yield
    finally:
        _NO_LOAD.on = prev


REGISTRY = ModelRegistry()

register = REGISTRY.register
acquire = REGISTRY.acquire
touch = REGISTRY.touch
error = REGISTRY.error
unload = REGISTRY.unload
lease = REGISTRY.lease
hold = REGISTRY.hold
release = REGISTRY.release
clear = REGISTRY.clear
status = REGISTRY.status
set_memory_hook = REGISTRY.set_memory_hook
set_sources = REGISTRY.set_sources
track = REGISTRY.track
in_use = REGISTRY.in_use
unload_idle = REGISTRY.unload_idle
details = REGISTRY.details
vram_budget_mb = REGISTRY.vram_budget_mb
