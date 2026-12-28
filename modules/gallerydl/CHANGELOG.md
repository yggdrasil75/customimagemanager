# gallerydl changelog

## 1.0.1

- Load order: loads after tagging when enabled (none of them is required).

## 1.0.2

- A pasted cookies.txt whose tabs became spaces (copied from a viewer, a chat, a terminal, or pasted into the desktop app) is repaired on save; cookies gallery-dl cannot read are refused with the reason instead of being saved (gallery-dl dropped them silently and fetched logged out). Save says how many cookies gallery-dl reads.
- The cookie file sits at an absolute path (it was relative to the server's working folder).

## 1.0.3

- Logins, cookies and extra options are encrypted in app_config.json.
- A cookies.txt is written only for the time gallery-dl runs, into the job's temporary folder. The copies in gdl_cookies/ are deleted at the next start.

## 1.0.4

- The thread that watches gallery-dl belongs to its download job and pauses with it.
