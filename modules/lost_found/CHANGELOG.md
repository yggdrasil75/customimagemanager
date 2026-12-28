# lost_found changelog

## 1.0.1

- A scan started by hand is the job `lost_found` (live, priority 3).
- A scan saves each file it finds at once instead of keeping the database locked while it hashes the rest.
- The periodic scan is planned by the thread manager.
