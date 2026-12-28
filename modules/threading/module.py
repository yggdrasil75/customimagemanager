"""! @file
@brief Thread manager registration: its settings, the priorities admins set, the idle
model unloading and its link to the model broker.
manager.py builds the ThreadManager first and calls this right after the host exists.
"""
import time

import model_registry

MODEL_SWEEP_SECONDS = 30.0


def _whole(limit):
    """! @brief A validator: an integer from 0 to `limit`."""
    return lambda v: max(0, min(limit, int(v or 0)))


def register(host):
    tm = host.thread_manager
    host.broker.thread_manager = tm
    for provs in getattr(host.broker, "_providers", {}).values():
        for p in provs.values():
            tm.register_model(p.key, gpu=p.gpu, resource=p.resource,
                              concurrency=p.concurrency, cost_mb=p.cost_mb)

    host.add_config_key("gpu_max_jobs", default=0, validate=_whole(256))
    host.add_settings_field(key="gpu_max_jobs", label="GPU jobs (0 = auto)",
                            kind="number", pane="general", section="system",
                            help="Background model jobs are admitted by device memory: small "
                                 "models run many at once, a 16 GB embedder one or two. Set a "
                                 "number only to cap that (e.g. if you see 'NMS time limit exceeded').")
    tm.set_gpu_max_jobs(lambda: host.config.get("gpu_max_jobs") or 0)

    host.add_config_key("model_idle_minutes", default=30, validate=_whole(100000))
    host.add_settings_field(key="model_idle_minutes", label="Unload idle models after (minutes)",
                            kind="number", pane="general", section="system",
                            help="A model nobody used for this long frees its memory. 0 = keep it until "
                                 "another model needs the room.")
    host.add_config_key("db_max_connections", default=0, validate=_whole(4096))
    host.add_settings_field(key="db_max_connections", label="Database connections (0 = auto)",
                            kind="number", pane="general", section="system",
                            help="Most connections open at once. Work waits for a free one above that.")

    def _priorities(v):
        """! @brief The saved overrides, without names or values that make no sense."""
        if not isinstance(v, dict):
            raise ValueError("an object of {job: 0-10}")
        return {str(k): tm.clean_priority(p) for k, p in v.items()}
    host.add_config_key("job_priorities", default={}, validate=_priorities,
                        on_change=lambda new, old: tm.set_priorities(new))

    def _startup():
        """! @brief Apply the saved priorities and start unloading idle models."""
        try:
            tm.set_priorities(host.config.get("job_priorities"))
        except (TypeError, ValueError) as e:
            host.logger.error(f"job priorities ignored: {e}")
        host.add_worker_source("model_unload", _claim, _unload, priority=5)
    host.on_startup(_startup)

    sweep = {"next": 0.0}

    def _claim():
        """! @brief The idle seconds to unload after, when a loaded model has been unused that long."""
        now = time.monotonic()
        minutes = host.config.get("model_idle_minutes") or 0
        if now < sweep["next"] or not minutes:
            return None
        sweep["next"] = now + MODEL_SWEEP_SECONDS
        idle = any(not m["in_use"] and m["idle_seconds"] >= minutes * 60 for m in model_registry.details())
        return minutes * 60 if idle else None

    def _unload(seconds):
        keys = model_registry.unload_idle(older_than=seconds)
        if keys:
            host.logger.info(f"unloaded idle models: {', '.join(keys)}")
