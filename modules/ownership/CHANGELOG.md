# ownership changelog

## 2.1.0

- Album sharing is declared with the UI kit in the albums module's Albums tab: a privacy badge on every album and, for the owner, a Share button opening the Share album dialog. The page script's album row hook and its own share dialog are gone.
- `/api/albums/share` and album-based access use the albums service and exist only while the albums module is on.
- Load order: loads after albums, ldap and trash when enabled (none of them is required).
- Library sharing (`/api/share/library`, `/api/share/users`) is gated on the Account & sharing tab's permission, `settings.sharing` (write to change a share), as its pane is.
- The Owner tab's editing, ownership and disk buttons also need write on `acl.manage` (the routes check it), Create link write on `shared_links`, the profile picture buttons write on `account.profile`.

## 2.1.1

- Pushing permissions to the disks is the job `host_acl_push`, the watch on them `host_acl`.
- Whom a user shares a library with is found through an index.
