# ftp changelog

## 1.0.1

- Uploads are held to storage quotas: the size was never known to the check, so every upload passed. A transfer that reaches the limit is now cut off, with the reason in the event log.
