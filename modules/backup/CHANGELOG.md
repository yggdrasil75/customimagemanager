# backup changelog

## 1.0.1

- Backups are the job `db_backup`, planned by the thread manager.

## 1.0.2

- Backups under the media folder are kept on the slowest storage tier.
- A backup is verified without file locks, so it can be on a network share.