# quotas changelog

## 1.1.0

- Pictures and videos copied straight into a user's folder past the quota are left out of the library: the file stays on disk, its owner gets one notification, and a later scan adds it once there is room. Files already in the library stay, and rebuilding a lost database refuses nothing.
- Uploads still waiting in the queue count, so many files sent at once can't pass the limit together.

## 1.1.1

- The count at startup is the background job `quotas_rescan` (priority 7).
