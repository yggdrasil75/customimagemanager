# notifications changelog

## 1.0.1

- Album owners are looked up through the albums service; opening an album notification sets the gallery's album scope while the albums module is on.
- Load order: loads after albums, album_activity and shared_links when enabled (none of them is required).

## 1.0.2

- The cleanup is the scheduled job `notifications_sweep`.
