"""! @file
@brief The global thread manager: every job's priority (0-10), the background
processor that runs the durable queues, fair-share pools, and memory / VRAM admission.

Priorities, lower first:
  0     foreground: someone is waiting for it. Everything else yields.
  1-4   live batch jobs: every job with a higher number pauses while one runs.
  5-9   background: started in order, never pausing what already runs.
  10    runs only while nothing else does.
A running job pauses at its next checkpoint() (paced() has one per item)."""
import os
import time
import threading
import collections
import itertools
import logging
from contextlib import contextmanager
from concurrent.futures import ThreadPoolExecutor

try:
    import psutil
    _PROC = psutil.Process()
except Exception:
    psutil = None
    _PROC = None

try:
    import torch
except Exception:
    torch = None

import model_registry

FOREGROUND = 0
LIVE = 3
LIVE_MAX = 4
BACKGROUND = 6
IDLE_ONLY = 10
RESERVED_SLOTS = 1
IDLE_SECONDS = 60
HISTORY_SIZE = 200
ERROR_MAX_CHARS = 300
MEM_BUDGET_FRAC = 0.8
MODEL_OVERHEAD = 1.05
MODEL_SETTLE_SECONDS = 8.0
## @brief A job paused this long takes one step, so a lock it holds can't block others for good.
PAUSE_STEP_SECONDS = 60.0
## @brief How long a client's request keeps the jobs below it waiting for the next one: a screen is many small requests.
HOLD_SECONDS = 2.0

def _gpu_kind():
    if torch is None:
        return "none"
    try:
        if not torch.cuda.is_available():
            return "none"
        props = torch.cuda.get_device_properties(0)
        vram = getattr(props, "total_memory", 0) or 0
        name = (getattr(props, "name", "") or "").lower()
        integrated_hint = getattr(props, "is_integrated", None)
        if integrated_hint is True:
            return "shared"
        if any(t in name for t in ("integrated", "igpu", " apu", "radeon graphics",
                                   "iris", "uhd graphics", "hd graphics", "vega")):
            return "shared"
        total_ram = 0
        if psutil is not None:
            try:
                total_ram = psutil.virtual_memory().total
            except Exception:
                total_ram = 0
        if total_ram and vram and abs(vram - total_ram) / total_ram < 0.12:
            return "shared"
        return "dedicated"
    except Exception:
        return "none"

def _detect_mem_limit_mb():
    """! @brief The memory limit this process runs under, in MB (0 = none): the cgroup
    limit (Docker --memory, k8s; v2 or v1), else total RAM. A limit at or above
    total RAM counts as none.
    """
    total = 0
    if psutil is not None:
        try:
            total = psutil.virtual_memory().total
        except Exception:
            total = 0
    limit = 0
    for path in ("/sys/fs/cgroup/memory.max",
                 "/sys/fs/cgroup/memory/memory.limit_in_bytes"):
        try:
            with open(path) as f:
                raw = f.read().strip()
            if raw and raw != "max":
                limit = int(raw)
                break
        except Exception:
            continue
    if limit and (limit < (total or limit + 1)) and limit < (1 << 62):
        return limit / (1024 * 1024)
    if total:
        return total / (1024 * 1024)
    return 0.0

def _default_max():
    n = os.cpu_count() or 8
    return max(2, n)

## @brief .job: the _Job this thread works for.
_TLS = threading.local()

## @brief fn(error) run on the job's thread after every background job (error: what it
## raised, or None). The app's DB layer ends a transaction a job left open here, as it
## does for a web request: pool threads are reused, so a transaction a failed job left
## open would otherwise go on holding the write lock through every later job.
_JOB_END_HOOKS = []


def on_job_end(fn):
    """! @brief Run fn(error) on the job's thread after every background job."""
    if fn not in _JOB_END_HOOKS:
        _JOB_END_HOOKS.append(fn)


## @brief fn() run as the last thing on a thread made by start().
_THREAD_END_HOOKS = []
## @brief fn() -> False when this thread can't be paused now (an open DB transaction).
_PAUSE_GUARDS = []


def on_thread_end(fn):
    """! @brief Run fn() at the end of every thread made by start()."""
    if fn not in _THREAD_END_HOOKS:
        _THREAD_END_HOOKS.append(fn)


def on_pause(fn):
    """! @brief Ask fn() before a job pauses; False lets it run on to its next checkpoint."""
    if fn not in _PAUSE_GUARDS:
        _PAUSE_GUARDS.append(fn)


def _run_hooks(hooks, *args):
    for fn in list(hooks):
        try:
            fn(*args)
        except Exception:
            pass


def _pausable():
    try:
        return all(fn() is not False for fn in list(_PAUSE_GUARDS))
    except Exception:
        return False


def clean_priority(value):
    """! @brief A priority as an int in 0-10. @throws ValueError for anything else."""
    p = int(value)
    if not FOREGROUND <= p <= IDLE_ONLY:
        raise ValueError("priority must be 0-10")
    return p


def _adopt_job(job, nice):
    """! @brief Pool thread initializer: work for `job`, reniced when it is background work."""
    _TLS.job = job
    if nice:
        _nice_worker()


class _Job:
    """! @brief One piece of work the manager knows of.
    @property slot     it takes a pool slot (a source's job; a start() thread has its own).
    @property fixed    an interactive request: always priority 0, never paused.
    @property waiting  not started yet.
    @property paused   stopped at a checkpoint.
    @property resting  in rest(): it waits for something outside, so nobody waits for it.
    @property boost    priority lent by a job waiting for a lock this one holds.
    """
    __slots__ = ("name", "key", "started", "slot", "fixed", "waiting", "paused", "resting", "boost", "call", "thread")

    def __init__(self, name, key=None, slot=False, fixed=False, waiting=False):
        self.name, self.key, self.started = name, key, time.time()
        self.slot, self.fixed, self.waiting = slot, fixed, waiting
        self.paused = self.resting = False
        self.boost = self.call = self.thread = None


class _Queue:
    """! @brief A queue worked off by one job at a time: the job starts with the first item
    and ends when the queue is empty."""

    def __init__(self, tm, name, handle, priority, batch):
        self._tm, self._name, self._handle = tm, name, handle
        self._priority, self._batch = priority, batch
        self._lock = threading.Lock()
        self._items = collections.deque()
        self._running = False

    def put(self, item, urgent=False):
        """! @brief Add an item. @param urgent  next in line, as a live job: someone waits for it."""
        with self._lock:
            self._items.appendleft(item) if urgent else self._items.append(item)
            start, self._running = not self._running, True
        self._tm._default_to(self._name, LIVE if urgent else self._priority)
        if start:
            self._tm.start(self._name, self._drain, priority=LIVE if urgent else self._priority)

    def __len__(self):
        return len(self._items)

    def _drain(self):
        while True:
            self._tm.checkpoint()
            with self._lock:
                items = [self._items.popleft() for _ in range(min(self._batch, len(self._items)))]
                if not items:
                    self._running = False
                    return
            try:
                self._handle(items if self._batch > 1 else items[0])
            except Exception as e:
                logging.getLogger("access").error(f"{self._name}: {type(e).__name__}: {e}", exc_info=True)


class _InheritLock:
    """! @brief A lock whose holder runs at the priority of whoever waits for it, so a
    paused job can't keep a more urgent one waiting. Use as a threading.Lock."""

    def __init__(self, tm):
        self._tm = tm
        self._lock = threading.Lock()
        self._holder = None

    def acquire(self, blocking=True):
        me = getattr(_TLS, "job", None)
        if not self._lock.acquire(blocking=False):
            if not blocking:
                return False
            want = self._tm.current_priority()
            while not self._lock.acquire(timeout=0.5):
                self._tm._lend(self._holder, want)
        self._holder = me
        return True

    def release(self):
        holder, self._holder = self._holder, None
        self._lock.release()
        self._tm._lend(holder, None)

    def locked(self):
        return self._lock.locked()

    def __enter__(self):
        self.acquire()
        return self

    def __exit__(self, *exc):
        self.release()
        return False


def _nice_worker(nice=10):
    """! @brief Lower this thread's priority (Linux, per thread) so background jobs yield to requests."""
    try:
        os.setpriority(os.PRIO_PROCESS, threading.get_native_id(), nice)
    except Exception:
        pass


class ThreadManager:
    """! @brief The global slot allocator: counts active tasks and hands each a fair share
    of the spare slots; also the memory / VRAM admission and the background
    processor that runs every durable queue.
    """

    def __init__(self):
        self._lock = threading.RLock()
        self._turn = threading.Condition(self._lock)
        self._active = 0
        self._get_last_activity = None
        self._in_request = lambda: True
        self._foreground = None
        self._holds = {}
        self._last_hold = 0.0
        self._request_priority = lambda: FOREGROUND
        self._sources = {}
        self._services = {}
        self._schedules = {}
        self._jobs = set()
        self._defaults = {}
        self._overrides = {}
        self._last_turn = {}
        self._turns = itertools.count(1)
        self._stats = {}
        self._paused = set()
        self._history = collections.deque(maxlen=HISTORY_SIZE)

    def priority(self, name):
        """! @brief The priority of a source or task: the admin's, else its own; a promoted
        source (set_foreground) is at least a live job."""
        with self._lock:
            p = self._overrides.get(name, self._defaults.get(name, BACKGROUND))
            return min(p, LIVE) if self._foreground == name else p

    def default_priority(self, name):
        """! @brief The priority a source or task was registered with."""
        with self._lock:
            return self._defaults.get(name, BACKGROUND)

    def known(self, name):
        """! @brief True for a registered source or a task that has run."""
        with self._lock:
            return name in self._sources or name in self._defaults or name in self._stats

    def priorities(self):
        """! @brief The admin's overrides {name: priority}."""
        with self._lock:
            return dict(self._overrides)

    def set_priorities(self, overrides):
        """! @brief Replace every override; running jobs follow at once."""
        clean = {str(k): clean_priority(v) for k, v in (overrides or {}).items()}
        with self._turn:
            self._overrides = clean
            self._turn.notify_all()
        self.wake()

    def _priority_of(self, job):
        if job.fixed:
            return FOREGROUND
        p = self.priority(job.name)
        return p if job.boost is None else min(p, job.boost)

    def current_priority(self):
        """! @brief The priority of the job this thread works for; 0 for a request."""
        job = getattr(_TLS, "job", None)
        if job is not None:
            return self._priority_of(job)
        return self._request_priority() if self._in_request() else BACKGROUND

    def set_request_source(self, in_request, priority=None):
        """! @brief Set fn() -> True on a thread that is answering a request, and fn() -> that
        request's priority (0 without it)."""
        self._in_request = in_request
        if priority is not None:
            self._request_priority = priority

    def interactive(self):
        """! @brief True when someone waits for this thread: a request, not a job."""
        job = getattr(_TLS, "job", None)
        return job.fixed if job is not None else bool(self._in_request()) and self._request_priority() == FOREGROUND

    def lock(self):
        """! @brief A lock for state a paced job holds while it runs (see _InheritLock)."""
        return _InheritLock(self)

    def _lend(self, job, priority):
        """! @brief Raise the holder of a lock to a waiter's priority (None ends it)."""
        if job is None or job.boost == priority:
            return
        with self._turn:
            job.boost = priority
            self._turn.notify_all()

    def _blocked(self, priority, me=None):
        """! @brief True while a running job keeps work of `priority` from running.
        @param me  the job asking, once it runs; None for one that has not started."""
        now = time.monotonic()
        if any(p < priority and now < until for p, until in self._holds.items()):
            return True
        for j in self._jobs:
            if j is me or j.waiting or j.resting or j.name in self._paused:
                continue
            q = self._priority_of(j)
            if priority >= IDLE_ONLY and (me is None or q < priority):
                return True
            if q <= LIVE_MAX and q < priority:
                return True
        return False

    def _wait_turn(self, job, starting=False, at_most=None):
        """! @brief Block until `job` may run. A running job is let on after
        PAUSE_STEP_SECONDS, unless an admin paused it; one that starts after `at_most`
        (a start() job an admin paused stays paused)."""
        give_up = None if at_most is None else time.monotonic() + at_most
        step_at = time.monotonic() + PAUSE_STEP_SECONDS
        with self._turn:
            while True:
                held = job.name in self._paused
                if not held and not self._blocked(self._priority_of(job), None if starting else job):
                    break
                if not starting and not held and time.monotonic() >= step_at:
                    break
                if give_up is not None and time.monotonic() >= give_up and not (held and job.call):
                    break
                if not starting and not job.paused:
                    job.paused = True
                    self.wake()
                self._turn.wait(1.0)
            job.paused = job.waiting = False

    def yield_wanted(self):
        """! @brief True when checkpoint() would pause this thread's job now: for a job that
        ends early and goes on later instead of standing still."""
        job = getattr(_TLS, "job", None)
        if job is None or job.fixed:
            return False
        with self._lock:
            return job.name in self._paused or self._blocked(self._priority_of(job), job)

    def checkpoint(self, process=None):
        """! @brief Pause here while a more urgent job runs or this one is paused. Call it
        between two items of a long job, holding no lock another job may need (or a lock()).
        Does nothing on a thread that runs no job.
        @param process  a running subprocess.Popen the job waits for: stopped meanwhile.
        @return the seconds it paused."""
        if not self.yield_wanted() or not _pausable():
            return 0.0
        began = time.monotonic()
        child = None
        if process is not None and psutil is not None:
            try:
                child = psutil.Process(process.pid)
                child.suspend()
            except psutil.Error:
                child = None
        try:
            self._wait_turn(_TLS.job)
        finally:
            if child is not None:
                try:
                    child.resume()
                except psutil.Error:
                    pass
        return time.monotonic() - began

    def rest(self, seconds):
        """! @brief time.sleep for a job that waits for something outside (a retry, disk space,
        a site's rate limit): it holds nobody back meanwhile. Then a checkpoint()."""
        job = getattr(_TLS, "job", None)
        if job is not None:
            with self._turn:
                job.resting = True
                self._turn.notify_all()
            self.wake()
        try:
            time.sleep(seconds)
        finally:
            if job is not None:
                job.resting = False
        self.checkpoint()

    def paced(self, items):
        """! @brief Iterate `items` with a checkpoint() before each."""
        for item in items:
            self.checkpoint()
            yield item

    def _add(self, job, priority=None):
        with self._turn:
            if priority is not None:
                self._defaults[job.name] = clean_priority(priority)
            self._jobs.add(job)
            self._turn.notify_all()

    def _drop(self, job):
        with self._turn:
            self._jobs.discard(job)
            self._turn.notify_all()
        self.wake()

    @contextmanager
    def _performing(self, job, at_most=None):
        """! @brief Run the block as `job`: its turn, its thread, its bookkeeping."""
        error, began = None, False
        _TLS.job = job
        try:
            self._wait_turn(job, starting=True, at_most=at_most)
            self._record_start(job)
            began = True
            yield
        except BaseException as e:
            error = e
            raise
        finally:
            _TLS.job = None
            if began:
                self._record_finish(job, error)
            self._drop(job)

    @contextmanager
    def task(self, name, priority=LIVE, key=None, at_most=None):
        """! @brief Run the block as the job `name` on this thread, once it is its turn.
        Inside another job it is part of that one.
        @param at_most  seconds to wait for the turn: somebody waits for the answer."""
        if getattr(_TLS, "job", None) is not None:
            yield
            return
        job = _Job(name, key, waiting=True)
        self._add(job, priority)
        with self._performing(job, at_most):
            yield

    def start(self, name, target, *args, priority=LIVE, key=None, at_most=None, **kwargs):
        """! @brief Run target(*args, **kwargs) as the job `name` on a thread of its own: the
        replacement for threading.Thread in a batch job. A call equal to one still waiting
        for its turn is not queued twice.
        @param name      a stable name: what Stats & jobs lists and prioritizes.
        @param priority  1-4 live, 5-9 background, 10 only when idle.
        @param key       what this run is about, shown beside the name.
        @param at_most   seconds to wait for its turn; then it runs beside the live jobs.
        @return the thread."""
        call = (target, args, kwargs)
        with self._lock:
            for j in self._jobs:
                if j.waiting and j.name == name and j.call == call:
                    return j.thread
            job = _Job(name, key, waiting=True)
            job.call = call
            job.thread = threading.Thread(target=self._run_thread, args=(job, at_most), name=name, daemon=True)
            self._add(job, priority)
        job.thread.start()
        return job.thread

    def _run_thread(self, job, at_most=None):
        target, args, kwargs = job.call
        if self._priority_of(job) > LIVE_MAX:
            _nice_worker()
        error = None
        try:
            with self._performing(job, at_most):
                try:
                    target(*args, **kwargs)
                except BaseException as e:
                    error = e
                    raise
                finally:
                    _run_hooks(_JOB_END_HOOKS, error)
        except Exception as e:
            logging.getLogger("access").error(f"job {job.name} failed: {type(e).__name__}: {e}", exc_info=True)
        finally:
            _run_hooks(_THREAD_END_HOOKS)

    def service(self, name, target, *args, **kwargs):
        """! @brief A thread that serves or waits as long as the app or its owner lives (a
        server, a link's loop, a child process's output): listed, but no job, so it has no
        priority and is never paused. Work it finds goes to start() or a source.
        @return the started thread."""
        def run():
            try:
                target(*args, **kwargs)
            finally:
                _run_hooks(_THREAD_END_HOOKS)
        t = threading.Thread(target=run, name=name, daemon=True)
        with self._lock:
            self._services = {n: s for n, s in self._services.items() if s[0].is_alive()}
            self._services[f"{name}#{id(t)}"] = (t, time.time())
            t.start()
        return t

    def services(self):
        """! @brief The live service threads: [{name, started}]."""
        with self._lock:
            return [{"name": t.name, "started": at} for t, at in self._services.values() if t.is_alive()]

    def helper(self, name, target, *args, **kwargs):
        """! @brief A second thread of the job that calls it (one that feeds or watches the
        first): it has the job's priority and pauses with it. @return the started thread."""
        job = getattr(_TLS, "job", None)

        def run():
            _TLS.job = job
            try:
                target(*args, **kwargs)
            finally:
                _TLS.job = None
                _run_hooks(_THREAD_END_HOOKS)
        t = threading.Thread(target=run, name=name, daemon=True)
        t.start()
        return t

    def every(self, name, seconds, fn, priority=BACKGROUND, due=None, first=None):
        """! @brief Run fn() as the job `name` again and again; skipped while it still runs.
        @param seconds  between two looks.
        @param due      fn() -> False to skip this time (cheap: it runs on the processor).
        @param priority a number, or fn() -> one: asked again at every look, also for a run
                        that waits or works.
        @param first    seconds until the first look, when not `seconds`."""
        self._schedule(name, seconds if first is None else first,
                       {"every": seconds, "fn": fn, "args": (), "priority": priority, "due": due})

    def later(self, name, seconds, fn, *args, priority=LIVE):
        """! @brief Run fn(*args) as the job `name` once, `seconds` from now. Asking again
        before that starts the wait over, so a burst ends in one run."""
        self._schedule(name, seconds, {"every": None, "fn": fn, "args": args, "priority": priority, "due": None})

    def queue(self, name, handle, priority=LIVE, batch=1):
        """! @brief A queue the job `name` works off one item at a time (see _Queue.put).
        @param handle  fn(item), or fn([items]) with batch > 1; its errors are logged.
        @return the queue."""
        return _Queue(self, name, handle, priority, batch)

    def _default_to(self, name, priority):
        with self._turn:
            self._defaults[name] = clean_priority(priority)
            self._turn.notify_all()

    def cancel_later(self, name):
        """! @brief Forget what every() or later() planned under `name`."""
        with self._lock:
            self._schedules.pop(name, None)

    def _schedule(self, name, seconds, plan):
        with self._lock:
            self._schedules[name] = {**plan, "at": time.monotonic() + seconds, "thread": None}
            self._ensure_processor()
        self.wake()

    def _run_schedules(self):
        """! @brief Start what is due. @return seconds until the next one (at most 1)."""
        now = time.monotonic()
        with self._lock:
            ready = [(n, s) for n, s in self._schedules.items() if s["at"] <= now]
            for n, s in ready:
                if s["every"] is None:
                    del self._schedules[n]
                else:
                    s["at"] = now + s["every"]
        for name, s in ready:
            alive = s["thread"] is not None and s["thread"].is_alive()
            if alive and not callable(s["priority"]):
                continue
            try:
                if not alive and s["due"] is not None and not s["due"]():
                    continue
                priority = clean_priority(s["priority"]() if callable(s["priority"]) else s["priority"])
            except Exception as e:
                logging.getLogger("access").error(f"schedule {name}: {type(e).__name__}: {e}")
                continue
            if alive:
                self._default_to(name, priority)
            else:
                s["thread"] = self.start(name, s["fn"], *s["args"], priority=priority)
        with self._lock:
            return min([1.0] + [max(0.0, s["at"] - now) for s in self._schedules.values()])

    def executor(self, workers, name):
        """! @brief A ThreadPoolExecutor its owner keeps and shuts down: a server's request
        threads, a decoder shared by many jobs. For the fan-out inside one job use pool()."""
        return ThreadPoolExecutor(max_workers=max(1, int(workers)), thread_name_prefix=name)

    @contextmanager
    def foreground_request(self, name="request"):
        """! @brief Priority 0 for the block: a request someone waits for. Every job pauses
        at its next checkpoint and none starts. Does nothing outside a request."""
        if getattr(_TLS, "job", None) is not None or not self.interactive():
            yield
            return
        job = _TLS.job = _Job(name, fixed=True)
        self._add(job)
        try:
            yield
        finally:
            _TLS.job = None
            self._drop(job)

    def hold(self, priority=FOREGROUND, seconds=HOLD_SECONDS):
        """! @brief A client's request that goes before the jobs: every job below `priority`
        pauses at its next checkpoint and none starts for `seconds`.
        @param priority  0 somebody at work on a screen, 1 a video, 2 music."""
        with self._lock:
            self._last_hold = time.time()
            self._holds[priority] = max(self._holds.get(priority, 0.0), time.monotonic() + seconds)

    def last_hold(self):
        """! @brief Epoch of the last hold()."""
        return self._last_hold

    def would_wait(self, name, priority):
        """! @brief True when a job `name` of `priority` could not start right now."""
        with self._lock:
            return name in self._paused or self._blocked(self._overrides.get(name, priority))

    def _stat(self, name):
        """! @brief The counter record of a source (created on first use; call under the lock)."""
        s = self._stats.get(name)
        if s is None:
            s = self._stats[name] = {
                "started": 0, "done": 0, "failed": 0, "running": 0,
                "total_seconds": 0.0, "last_seconds": None, "max_seconds": 0.0,
                "last_started": None, "last_finished": None, "last_error": ""}
        return s

    def _record_start(self, job):
        """! @brief Count a started job."""
        with self._lock:
            job.started = time.time()
            s = self._stat(job.name)
            s["started"] += 1
            s["running"] += 1
            s["last_started"] = job.started

    def _record_finish(self, job, error):
        """! @brief Count a finished job: duration, outcome, the history ring."""
        now = time.time()
        secs = max(0.0, now - job.started)
        err = f"{type(error).__name__}: {error}"[:ERROR_MAX_CHARS] if error is not None else ""
        with self._lock:
            s = self._stat(job.name)
            s["running"] = max(0, s["running"] - 1)
            s["done" if error is None else "failed"] += 1
            s["total_seconds"] += secs
            s["last_seconds"] = round(secs, 4)
            s["max_seconds"] = max(s["max_seconds"], secs)
            s["last_finished"] = now
            if error is not None:
                s["last_error"] = err
            self._history.append({"source": job.name, "key": job.key, "started": job.started,
                                  "seconds": round(secs, 4), "ok": error is None, "error": err})

    def pause_source(self, name):
        """! @brief Stop starting a source's or task's jobs; running ones stop at their next
        checkpoint. @return True when it exists."""
        with self._turn:
            known = self.known(name)
            if known:
                self._paused.add(name)
                self._turn.notify_all()
        return known

    def resume_source(self, name):
        """! @brief Dispatch a paused source again. @return True when it was paused."""
        with self._turn:
            was = name in self._paused
            self._paused.discard(name)
            self._turn.notify_all()
        if was:
            self.wake()
        return was

    def paused_sources(self):
        """! @brief The names of the paused sources."""
        with self._lock:
            return sorted(self._paused)

    def source_stats(self):
        """! @brief Per source and task: counters, priority, paused state and its jobs:
        {name: {started, done, failed, running, total_seconds, last_seconds, max_seconds,
        last_started, last_finished, last_error, avg_seconds, paused, priority, default_priority,
        overridden, waiting, running_jobs: [{key, started, seconds, yielding}]}}."""
        now = time.time()
        with self._lock:
            names = set(self._sources) | set(self._stats) | set(self._defaults)
            out = {}
            for name in sorted(names):
                s = dict(self._stat(name))
                finished = s["done"] + s["failed"]
                s["avg_seconds"] = round(s["total_seconds"] / finished, 4) if finished else None
                s["total_seconds"] = round(s["total_seconds"], 4)
                s["max_seconds"] = round(s["max_seconds"], 4)
                s["paused"] = name in self._paused
                s["priority"] = self.priority(name)
                s["default_priority"] = self.default_priority(name)
                s["overridden"] = name in self._overrides
                mine = [j for j in self._jobs if j.name == name]
                s["waiting"] = sum(1 for j in mine if j.waiting)
                s["running_jobs"] = [
                    {"key": j.key, "started": j.started, "seconds": round(now - j.started, 3),
                     "yielding": j.paused} for j in mine if not j.waiting]
                out[name] = s
            return out

    def history(self, n=None):
        """! @brief The last finished jobs, newest first: [{source, key, started, seconds, ok, error}]."""
        with self._lock:
            items = list(self._history)
        items.reverse()
        return items if n is None else items[:max(0, int(n))]

    def max_slots(self):
        """! @brief Total slots: the CPU count, at least 2."""
        return _default_max()

    def reserved(self):
        """! @brief Slots kept free for responsiveness (at least 1 spare remains)."""
        return max(0, min(RESERVED_SLOTS, self.max_slots() - 1))

    def spare(self):
        """! @brief Slots available to background and feature tasks."""
        return max(1, self.max_slots() - self.reserved())

    def face_batch_size(self):
        kind = self.gpu_kind()
        if kind == "dedicated":
            vram_gb = 0.0
            try:
                if torch is not None and torch.cuda.is_available():
                    vram_gb = torch.cuda.get_device_properties(0).total_memory / (1024 ** 3)
            except Exception:
                vram_gb = 0.0
            n = int(vram_gb * 2)
            b = 1
            while b * 2 <= n:
                b *= 2
            return max(4, min(64, b))
        if kind == "shared":
            return 4
        return max(1, min(8, (os.cpu_count() or 1)))

    def slots_for(self, want=None):
        """! @brief One task's fair share of the spare slots (at least 1, at most `want`)."""
        with self._lock:
            active = max(1, self._active)
            share = max(1, self.spare() // active)
        if want is not None:
            share = min(share, max(1, int(want)))
        return share

    def _enter(self):
        with self._lock:
            self._active += 1

    def _leave(self):
        with self._lock:
            self._active = max(0, self._active - 1)

    def pool(self, want=None, name=None, io=False):
        """! @brief A ThreadPoolExecutor sized to this task's fair share, for a `with` block.
        Its threads work for the caller's job.
        @param io  they wait for something else (an LLM server, a site): `want` of them, whatever
                   the CPU share.

            with tm.pool(want=8) as ex:
                ex.map(...)
        """
        return _ManagedPool(self, want, name, io)

    def run(self, fn, iterable, want=None, name=None):
        """! @brief executor.map over a fair-share pool. @return results in input order."""
        with self.pool(want=want, name=name) as ex:
            return list(ex.map(fn, iterable))

    def register_source(self, name, claim, handle, key_of=None, cost_of=None, priority=BACKGROUND):
        """! @brief Register a durable work source for the background processor, which fills
        the free pool slots with claim() results in priority order; equals take turns.
        @param claim     fn() -> the next job, or None.
        @param handle    fn(job) runs it.
        @param key_of    fn(job) -> serialisation key (one job per key at a time).
        @param cost_of   fn(job) -> MB to reserve.
        @param priority  0-10, see the file header.
        """
        with self._lock:
            self._defaults[name] = clean_priority(priority)
            self._sources[name] = {"claim": claim, "handle": handle,
                                   "key_of": key_of, "cost_of": cost_of}
            self._ensure_processor()

    def can_afford(self, cost_mb, inflight_hint=None):
        """! @brief True when a job of `cost_mb` may start now: it fits the headroom, or
        nothing is running (one job always runs, so an oversized one can't deadlock).
        No budget = always True.
        """
        if cost_mb is None or cost_mb <= 0:
            return True
        if self.mem_budget_mb() <= 0:
            return True
        with self._lock:
            running = sum(1 for j in self._jobs if j.slot)
        if (inflight_hint if inflight_hint is not None else running) == 0:
            return True
        return self.mem_headroom_mb() >= cost_mb

    def wake(self):
        """! @brief Wake the background processor now."""
        ev = getattr(self, "_wake", None)
        if ev is not None:
            ev.set()

    def set_foreground(self, name):
        """! @brief Promote a source to a live job until its queue is empty."""
        with self._turn:
            self._foreground = name
            self._turn.notify_all()
        self.wake()

    def clear_foreground(self, name=None):
        """! @brief End the promotion (only of `name` when given, so a stale clear can't cancel a newer one)."""
        with self._turn:
            if name is None or self._foreground == name:
                self._foreground = None
            self._turn.notify_all()
        self.wake()

    def foreground(self):
        with self._lock:
            return self._foreground

    def _ensure_processor(self):
        """! @brief Start the processor once (call under the lock). Live and background jobs
        have separate pools: a thread's nice value can be raised but not lowered again."""
        if getattr(self, "_proc_started", False):
            return
        self._proc_started = True
        self._wake = threading.Event()
        n = self.max_slots()
        self._pools = {
            True: ThreadPoolExecutor(max_workers=n * (LIVE_MAX + 1), thread_name_prefix="live"),
            False: ThreadPoolExecutor(max_workers=n * (LIVE_MAX + 1), thread_name_prefix="bg", initializer=_nice_worker)}
        threading.Thread(target=self._process_loop, daemon=True, name="bg-processor").start()

    def _can_start(self, name):
        """! @brief True when a job of `name` may take a pool slot now. A live job counts only
        jobs at least as urgent: the others pause, or finish beside it."""
        with self._lock:
            p = self.priority(name)
            if self._blocked(p):
                return False
            busy = [self._priority_of(j) for j in self._jobs if j.slot and not (j.paused or j.resting)]
            if p == FOREGROUND:
                return busy.count(FOREGROUND) < self.max_slots()
            if p <= LIVE_MAX:
                return sum(1 for q in busy if q <= p) < self.spare()
            return len(busy) < self.spare()

    def _dispatch(self, src_name, src):
        """! @brief Claim one job of a source and hand it to a pool. @return False when it had none."""
        key_of, cost_of = src["key_of"], src["cost_of"]
        try:
            work = src["claim"]()
        except Exception:
            return False
        if work is None:
            return False
        key = (key_of(work) if key_of else None) or None
        cost = 0.0
        if cost_of:
            try:
                cost = float(cost_of(work) or 0.0)
            except Exception:
                cost = 0.0
        job = _Job(src_name, key, slot=True)

        def _run():
            _TLS.job = job
            error = None
            try:
                src["handle"](work)
            except BaseException as e:
                error = e
                raise
            finally:
                _run_hooks(_JOB_END_HOOKS, error)
                _TLS.job = None
                self._record_finish(job, error)
                self._release_job(key, cost)
                self._drop(job)

        self._commit_mem(cost)
        self._record_start(job)
        self._add(job)
        try:
            self._pools[self.priority(src_name) <= LIVE_MAX].submit(_run)
        except RuntimeError:
            self._exiting = True
            self._release_job(key, cost)
            self._drop(job)
            return False
        return True

    def _release_job(self, key, cost):
        self._uncommit_mem(cost)
        if key:
            self.release_key(key)

    def _process_loop(self):
        while not getattr(self, "_exiting", False):
            try:
                pause = self._run_schedules()
                if not self._process_once():
                    self._wake.wait(timeout=pause)
                    self._wake.clear()
            except Exception:
                time.sleep(1.0)

    def _process_once(self):
        """! @brief One pass: start what may start, the most urgent source first and equals in
        turn, one job at a time. @return True when a job started."""
        with self._lock:
            ready = {n: s for n, s in self._sources.items() if n not in self._paused}
        started = False
        while ready:
            name = min(ready, key=lambda n: (self.priority(n), self._last_turn.get(n, 0)))
            if not self._can_start(name):
                break
            if self._dispatch(name, ready[name]):
                self._last_turn[name] = next(self._turns)
                started = True
                continue
            del ready[name]
            if name == self.foreground() and not self.inflight(name):
                self.clear_foreground(name)
        return started

    def inflight(self, name=None):
        """! @brief Jobs running for one source or task, or all."""
        with self._lock:
            return sum(1 for j in self._jobs
                       if not j.waiting and not j.fixed and (name is None or j.name == name))

    def rss_mb(self):
        """! @brief Resident memory in MB, or 0."""
        if _PROC is not None:
            try:
                return _PROC.memory_info().rss / (1024 * 1024)
            except Exception:
                pass
        try:
            with open(f"/proc/{os.getpid()}/statm") as f:
                pages = int(f.read().split()[1])
            return pages * (os.sysconf("SC_PAGE_SIZE") / (1024 * 1024))
        except Exception:
            return 0.0

    def mem_budget_mb(self):
        """! @brief Soft RSS budget in MB: CIM_MEM_BUDGET_MB (0 disables), else the cgroup
        limit, else total RAM, times CIM_MEM_BUDGET_FRAC (0.8); 0 when nothing is
        known. Cached briefly.
        """
        now = time.time()
        cached = getattr(self, "_budget_cache", None)
        if cached and now - cached[1] < 10:
            return cached[0]
        limit = _detect_mem_limit_mb()
        budget = int(limit * MEM_BUDGET_FRAC) if limit else 0
        self._budget_cache = (budget, now)
        return budget

    def memory_pressure(self):
        budget = self.mem_budget_mb()
        if budget <= 0:
            return 0.0
        with self._lock:
            committed = getattr(self, "_committed_mb", 0.0)
        return (self.rss_mb() + committed) / budget

    def under_memory_pressure(self, threshold=0.9):
        """! @brief True when RSS is within `threshold` of the budget."""
        return self.memory_pressure() >= threshold

    def ingest_pressure(self):
        """! @brief How loaded the background pool is (for inline vs queued uploads).
        @return {busy, spare, free, mem, saturated}.
        """
        with self._lock:
            busy = sum(1 for j in self._jobs if j.slot and not (j.paused or j.resting))
        spare = self.spare()
        free  = spare - busy
        mem   = self.memory_pressure()
        return {"busy": busy, "spare": spare, "free": free, "mem": mem,
                "saturated": free <= 0 or mem >= 0.9}

    def mem_headroom_mb(self):
        """! @brief Budget left: budget - RSS - committed job costs (inf without a budget)."""
        budget = self.mem_budget_mb()
        if budget <= 0:
            return float("inf")
        with self._lock:
            committed = getattr(self, "_committed_mb", 0.0)
        return budget - self.rss_mb() - committed

    def _commit_mem(self, cost_mb):
        with self._lock:
            self._committed_mb = getattr(self, "_committed_mb", 0.0) + max(0.0, cost_mb)

    def _uncommit_mem(self, cost_mb):
        with self._lock:
            self._committed_mb = max(0.0,
                getattr(self, "_committed_mb", 0.0) - max(0.0, cost_mb))

    def gpu_kind(self):
        """! @brief "dedicated", "shared" or "none" (cached)."""
        k = getattr(self, "_gpu_kind_cache", None)
        if k is None:
            k = self._gpu_kind_cache = _gpu_kind()
        return k

    def vram_budget_mb(self):
        """! @brief Budget for dedicated VRAM: a share of the card less what other programs
        hold (model_registry). 0 without one (shared GPUs use the RAM budget)."""
        return model_registry.vram_budget_mb() if self.gpu_kind() == "dedicated" else 0

    def vram_headroom_mb(self):
        """! @brief VRAM budget left (inf without one)."""
        if self.vram_budget_mb() <= 0:
            return float("inf")
        with self._lock:
            committed = getattr(self, "_committed_vram_mb", 0.0)
        return self.vram_budget_mb() - committed

    def model_cost_target(self, gpu=False, device=None):
        if device is not None:
            d = str(device).lower()
            on_cuda = d.startswith("cuda") or d.startswith("gpu")
            if not on_cuda:
                return "ram"
            return "vram" if self.gpu_kind() == "dedicated" else "ram"
        if gpu and self.gpu_kind() == "dedicated":
            return "vram"
        return "ram"

    def model_overhead_factor(self):
        return MODEL_OVERHEAD

    def can_load_model(self, cost_mb, gpu=False, device=None):
        if cost_mb is None or cost_mb <= 0:
            return True
        cost_mb = cost_mb * self.model_overhead_factor()
        if self.model_cost_target(gpu, device) == "vram":
            if self.vram_budget_mb() <= 0:
                return True
            with self._lock:
                committed = getattr(self, "_committed_vram_mb", 0.0)
            if committed <= 0:
                return True
            return self.vram_headroom_mb() >= cost_mb
        return self.can_afford(cost_mb)

    def reserve_model(self, cost_mb, gpu=False, device=None):
        padded = float(cost_mb or 0.0) * self.model_overhead_factor()
        target = self.model_cost_target(bool(gpu), device)
        return _ModelReservation(self, padded, target)

    def _commit_vram(self, cost_mb):
        with self._lock:
            self._committed_vram_mb = getattr(self, "_committed_vram_mb", 0.0) + max(0.0, cost_mb)

    def _uncommit_vram(self, cost_mb):
        with self._lock:
            self._committed_vram_mb = max(0.0,
                getattr(self, "_committed_vram_mb", 0.0) - max(0.0, cost_mb))

    def set_activity_source(self, get_last_activity):
        """! @brief Set fn() -> epoch of the last user activity."""
        self._get_last_activity = get_last_activity

    def idle_secs(self):
        return IDLE_SECONDS

    def seconds_since_activity(self):
        if self._get_last_activity is None:
            return float("inf")
        try:
            return max(0.0, time.time() - float(self._get_last_activity()))
        except Exception:
            return float("inf")

    def is_idle(self):
        """! @brief True when the app has been quiet long enough and memory isn't tight."""
        return self.seconds_since_activity() >= self.idle_secs()

    def try_acquire_key(self, key):
        """! @brief Claim a serialisation key (e.g. one download per site) without blocking.
        @return True when claimed (call release_key), False when held elsewhere.
        """
        with self._lock:
            held = getattr(self, "_keys", None)
            if held is None:
                held = self._keys = set()
            if key in held:
                return False
            held.add(key)
            return True

    JOB_MIN_MB = 384
    JOB_FRAC = 0.5

    def register_model(self, key, *, gpu=False, resource=None, concurrency=1, cost_mb=0):
        """! @brief Sign a model up for job admission (key "<capability>:<provider>"). A GPU
        model's job reserves a working set of device memory, an external one a slot of its
        concurrency; a CPU model's is bound by the pool and the RAM budget alone.
        @param resource     external backend name; its budget is `concurrency`.
        @param gpu          budget it against device memory; neither = CPU.
        """
        with self._lock:
            models = getattr(self, "_models", None)
            if models is None:
                models = self._models = {}
            models[key] = {"gpu": bool(gpu), "resource": resource,
                           "concurrency": concurrency, "cost_mb": float(cost_mb or 0)}

    def models(self):
        with self._lock:
            return dict(getattr(self, "_models", {}))

    def set_gpu_max_jobs(self, n_or_fn):
        """! @brief Ceiling on concurrent background GPU jobs (int or callable; 0 = memory alone)."""
        self._gpu_max_jobs = n_or_fn

    def gpu_max_jobs(self):
        v = getattr(self, "_gpu_max_jobs", 0)
        try:
            return max(0, int((v() if callable(v) else v) or 0))
        except Exception:
            return 0

    def job_cost_mb(self, key):
        m = self.models().get(key) or {}
        return max(self.JOB_MIN_MB, m.get("cost_mb", 0.0) * self.JOB_FRAC)

    def gpu_job_headroom_mb(self):
        """! @brief Device memory left for jobs (VRAM budget on a card, RAM budget on an APU)."""
        with self._lock:
            jobs = getattr(self, "_committed_gpu_job_mb", 0.0)
            loaded = getattr(self, "_committed_vram_mb", 0.0)
        if self.gpu_kind() == "dedicated":
            budget = self.vram_budget_mb()
            return (budget - loaded - jobs) if budget > 0 else float("inf")
        return self.mem_headroom_mb() - jobs

    def gpu_jobs_running(self):
        with self._lock:
            return len(getattr(self, "_gpu_jobs", {}))

    def try_acquire_model(self, key):
        """! @brief Admit one background job on a model.
        @return a token for release_model() ("" when ungated), or None when the device
                or resource is full or in foreground use.
        """
        m = self.models().get(key) or {}
        if m.get("resource"):
            c = m.get("concurrency", 1)
            try:
                limit = int(c() if callable(c) else c) or 1
            except Exception:
                limit = 1
            return self.try_acquire_slot(m["resource"], limit)
        if not (m.get("gpu") and self.gpu_kind() != "none"):
            return ""
        with self._lock:
            if getattr(self, "_fg_use", {}).get("gpu", 0) > 0:
                return None
            jobs = getattr(self, "_gpu_jobs", None)
            if jobs is None:
                jobs = self._gpu_jobs = {}
            ceiling = self.gpu_max_jobs()
            if ceiling and len(jobs) >= ceiling:
                return None
            if len(jobs) >= self.spare():
                return None
            cost = self.job_cost_mb(key)
            if jobs and self.gpu_job_headroom_mb() < cost:
                return None
            tok = f"gpujob#{getattr(self, '_gpu_job_seq', 0)}"
            self._gpu_job_seq = getattr(self, "_gpu_job_seq", 0) + 1
            jobs[tok] = cost
            self._committed_gpu_job_mb = getattr(self, "_committed_gpu_job_mb", 0.0) + cost
            return tok

    def release_model(self, token):
        """! @brief Return what try_acquire_model handed out."""
        if not token:
            return
        with self._lock:
            jobs = getattr(self, "_gpu_jobs", {})
            if token in jobs:
                self._committed_gpu_job_mb = max(0.0, getattr(self, "_committed_gpu_job_mb", 0.0) - jobs.pop(token))
                self.wake()
                return
        self.release_key(token)

    def try_acquire_slot(self, resource, limit=1):
        """! @brief Claim one of `limit` background slots on a resource.
        @return the key for release_key(), or None when full or in foreground use.
        """
        with self._lock:
            if getattr(self, "_fg_use", {}).get(resource, 0) > 0:
                return None
        for i in range(max(1, int(limit or 1))):
            key = f"{resource}#{i}"
            if self.try_acquire_key(key):
                return key
        return None

    @contextmanager
    def foreground_use(self, resource):
        """! @brief Context manager for interactive use of `resource` ("gpu", "cpu", an endpoint):
        no background job gets it meanwhile, and the use counts as priority 0."""
        with self._lock:
            fg = getattr(self, "_fg_use", None)
            if fg is None:
                fg = self._fg_use = {}
            fg[resource] = fg.get(resource, 0) + 1
        try:
            with self.foreground_request(resource):
                yield
        finally:
            with self._lock:
                self._fg_use[resource] = max(0, self._fg_use.get(resource, 1) - 1)
            self.wake()

    def in_worker(self):
        """! @brief True on a thread that runs a job (a source's, a task's, or its pool)."""
        job = getattr(_TLS, "job", None)
        return job is not None and not job.fixed

    def key_free(self, key):
        """! @brief True when `key` is free (peek only)."""
        with self._lock:
            held = getattr(self, "_keys", None)
            return not (held and key in held)

    def release_key(self, key):
        """! @brief Release a key (no-op when not held)."""
        with self._lock:
            held = getattr(self, "_keys", None)
            if held is not None:
                held.discard(key)

    def held_keys(self):
        with self._lock:
            return set(getattr(self, "_keys", None) or ())

    def status(self):
        with self._lock:
            active = self._active
        return {
            "max_slots": self.max_slots(),
            "reserved": self.reserved(),
            "spare": self.spare(),
            "active_tasks": active,
            "slots_each": self.slots_for(),
            "rss_mb": round(self.rss_mb(), 1),
            "mem_budget_mb": self.mem_budget_mb(),
            "mem_headroom_mb": (round(self.mem_headroom_mb(), 1)
                                if self.mem_budget_mb() > 0 else None),
            "committed_mb": round(getattr(self, "_committed_mb", 0.0), 1),
            "memory_pressure": round(self.memory_pressure(), 3),
            "gpu_kind": self.gpu_kind(),
            "vram_budget_mb": self.vram_budget_mb(),
            "vram_headroom_mb": (round(self.vram_headroom_mb(), 1)
                                 if self.vram_budget_mb() > 0 else None),
            "committed_vram_mb": round(getattr(self, "_committed_vram_mb", 0.0), 1),
            "idle": self.is_idle(),
            "seconds_since_activity": round(self.seconds_since_activity(), 1),
            "held_keys": sorted(self.held_keys()),
        }

class _ModelReservation:
    """! @brief Reserve a model's memory for a `with` block.
    VRAM (dedicated card): held for the whole block; those bytes are not in RSS.
    RAM (CPU or shared GPU): covers the load spike, then settles, because RSS
    then counts the model and holding it would count it twice.
    """

    def resize(self, new_cost_mb):
        """! @brief Adjust to the measured cost (plus overhead pad) on the current pool."""
        new_cost = max(0.0, float(new_cost_mb or 0.0)) * self._tm.model_overhead_factor()
        if not self._active:
            self._cost = new_cost
            return
        delta = new_cost - self._cost
        if abs(delta) < 0.5:
            return
        if self._target == "vram":
            self._tm._commit_vram(delta) if delta > 0 else self._tm._uncommit_vram(-delta)
        else:
            self._tm._commit_mem(delta) if delta > 0 else self._tm._uncommit_mem(-delta)
        self._cost = new_cost

    def retarget(self, device):
        new_target = self._tm.model_cost_target(device=device)
        if new_target == self._target:
            return
        if self._active and self._cost > 0:
            if self._target == "vram":
                self._tm._uncommit_vram(self._cost)
                self._tm._commit_mem(self._cost)
            else:
                self._tm._uncommit_mem(self._cost)
                self._tm._commit_vram(self._cost)
        self._target = new_target

    def __init__(self, tm, cost_mb, target):
        self._tm = tm
        self._cost = max(0.0, cost_mb)
        self._target = target
        self._active = False

    def __enter__(self):
        if self._cost <= 0:
            return self
        if self._target == "vram":
            self._tm._commit_vram(self._cost)
        else:
            self._tm._commit_mem(self._cost)
        self._active = True
        return self

    def settle(self):
        """! @brief Release a RAM reservation after CIM_MODEL_SETTLE_SECS (8 s): a fresh
        model's memory faults in lazily, so RSS lags behind. No-op for VRAM.
        """
        if not (self._active and self._target == "ram"):
            return
        delay = MODEL_SETTLE_SECONDS
        if delay <= 0:
            self._tm._uncommit_mem(self._cost); self._active = False
            return
        def _release(cost=self._cost):
            self._tm._uncommit_mem(cost)
        self._active = False
        t = threading.Timer(delay, _release)
        t.daemon = True
        t.start()

    def __exit__(self, exc_type, exc, tb):
        if self._active:
            if self._target == "vram":
                self._tm._uncommit_vram(self._cost)
            else:
                self._tm._uncommit_mem(self._cost)
            self._active = False
        return False

class _ManagedPool:
    """! @brief What ThreadManager.pool() returns: counts the task and sizes the executor."""

    def __init__(self, tm, want, name, io=False):
        self._tm = tm
        self._io = io
        self._want = want
        self._name = name
        self._ex = None

    def __enter__(self):
        if not self._io:
            self._tm._enter()
        workers = max(1, int(self._want or 1)) if self._io else self._tm.slots_for(self._want)
        kw = {"max_workers": workers, "initializer": _adopt_job,
              "initargs": (getattr(_TLS, "job", None), self._tm.current_priority() > LIVE_MAX)}
        if self._name:
            kw["thread_name_prefix"] = self._name
        self._ex = ThreadPoolExecutor(**kw)
        return self._ex

    def __exit__(self, exc_type, exc, tb):
        try:
            if self._ex is not None:
                self._ex.shutdown(wait=True)
        finally:
            if not self._io:
                self._tm._leave()
        return False

MANAGER = ThreadManager()

max_slots = MANAGER.max_slots
spare = MANAGER.spare
slots_for = MANAGER.slots_for
pool = MANAGER.pool
run = MANAGER.run
register_source = MANAGER.register_source
wake = MANAGER.wake
set_foreground = MANAGER.set_foreground
clear_foreground = MANAGER.clear_foreground
foreground = MANAGER.foreground
rss_mb = MANAGER.rss_mb
mem_budget_mb = MANAGER.mem_budget_mb
mem_headroom_mb = MANAGER.mem_headroom_mb
can_afford = MANAGER.can_afford
gpu_kind = MANAGER.gpu_kind
vram_budget_mb = MANAGER.vram_budget_mb
vram_headroom_mb = MANAGER.vram_headroom_mb
can_load_model = MANAGER.can_load_model
reserve_model = MANAGER.reserve_model
memory_pressure = MANAGER.memory_pressure
under_memory_pressure = MANAGER.under_memory_pressure
set_activity_source = MANAGER.set_activity_source
is_idle = MANAGER.is_idle
try_acquire_key = MANAGER.try_acquire_key
key_free = MANAGER.key_free
release_key = MANAGER.release_key
held_keys = MANAGER.held_keys
seconds_since_activity = MANAGER.seconds_since_activity
status = MANAGER.status
register_model = MANAGER.register_model
models = MANAGER.models
try_acquire_model = MANAGER.try_acquire_model
release_model = MANAGER.release_model
set_gpu_max_jobs = MANAGER.set_gpu_max_jobs
gpu_max_jobs = MANAGER.gpu_max_jobs
gpu_jobs_running = MANAGER.gpu_jobs_running
job_cost_mb = MANAGER.job_cost_mb
gpu_job_headroom_mb = MANAGER.gpu_job_headroom_mb
try_acquire_slot = MANAGER.try_acquire_slot
foreground_use = MANAGER.foreground_use
in_worker = MANAGER.in_worker
inflight = MANAGER.inflight
priority = MANAGER.priority
default_priority = MANAGER.default_priority
known = MANAGER.known
priorities = MANAGER.priorities
set_priorities = MANAGER.set_priorities
current_priority = MANAGER.current_priority
set_request_source = MANAGER.set_request_source
interactive = MANAGER.interactive
checkpoint = MANAGER.checkpoint
yield_wanted = MANAGER.yield_wanted
rest = MANAGER.rest
paced = MANAGER.paced
task = MANAGER.task
start = MANAGER.start
service = MANAGER.service
services = MANAGER.services
helper = MANAGER.helper
every = MANAGER.every
later = MANAGER.later
queue = MANAGER.queue
cancel_later = MANAGER.cancel_later
executor = MANAGER.executor
foreground_request = MANAGER.foreground_request
hold = MANAGER.hold
last_hold = MANAGER.last_hold
would_wait = MANAGER.would_wait
lock = MANAGER.lock
ingest_pressure = MANAGER.ingest_pressure
source_stats = MANAGER.source_stats
history = MANAGER.history
pause_source = MANAGER.pause_source
resume_source = MANAGER.resume_source
paused_sources = MANAGER.paused_sources