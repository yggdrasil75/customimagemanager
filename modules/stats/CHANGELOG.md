# stats changelog

## 1.0.1

- Load order: loads after quotas and version when enabled (none of them is required).
- The Server section in Settings -> Info shows only to requesters who may read `stats`.

## 1.1.0

- Sources show their priority (0-10) with Raise, Lower and Reset; the choice is saved and running jobs follow at once. `POST /api/stats/jobs/priority {source, priority | delta | reset}`.
- Batch jobs that ran on threads of their own (scans, bulk edits, training...) are listed too. Pause now also stops a running job at its next step, and a job that waits for a more urgent one says so.
- New Models tab: the loaded models, their memory, whether they are in use, and Unload. `POST /api/stats/models/unload {key}`.
- A bar for the open database connections.
- The library is measured only while nothing else runs (priority 10).
- A bar for database writes: how many had to wait, the longest wait and the longest write, and which one it was when it was slow.
