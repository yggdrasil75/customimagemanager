# threading changelog

## 0.9.2

- Every job has a priority from 0 to 10. 0 is a request someone waits for, 1-4 are live batch jobs that pause everything below them, 5-9 are background jobs started in order that pause nothing, 10 runs only while nothing else does.
- A running job pauses at its next checkpoint (between two files). A job with a database transaction open is not paused, one that holds a `lock()` gets the priority of whoever waits for it, and a paused job takes one step a minute so nothing can block for good. A job that waits for a retry or for disk space (`rest(seconds)`) holds nobody back.
- `start(name, fn, *args, priority=)` runs a batch job on a thread of its own with a priority, counters and history; `task(name, priority=)` does so for a block, `paced(items)` / `checkpoint()` are where a job may pause.
- `register_source(..., priority=)`; sources of the same priority take turns, one job each.
- `set_foreground(name)` makes a source a live job until its queue is empty, instead of giving it the whole pool.
- An interactive model call holds off new background GPU jobs.
- `set_priorities({name: priority})`: an admin's choices, saved as the setting `job_priorities`.
- The VRAM budget leaves out what other programs hold on the card.
- New settings (General, system): Unload idle models after (minutes), Database connections.
- Every background thread of the app comes from here: `service` (a server or a loop that lives as long as the app), `helper` (a second thread of a job), `every` and `later` (schedules and delayed runs), `queue` (a list worked off by one job), `executor` and `pool(io=True)`.
- `checkpoint(process=)` stops a job's child process (ffmpeg) while the job is paused.
- A job that fails is logged.
- `hold(priority, seconds)`: a client's request that goes before the jobs. Those below `priority` pause for a moment: 0 for somebody at work, 1 for a video, 2 for music.
- `would_wait(name, priority)`; `task(..., at_most=)` starts after that long at the latest.
- `client_use.py`: tells somebody at work from a page left open, a video, music and an upload.
- `every(priority=fn)`: a job whose urgency changes, also while it waits or runs.
- `start(..., at_most=)`: starts beside the live jobs after that many seconds, for a job that must not wait for hours.