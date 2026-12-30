# Changelog

## 0.9.1: changes since 0.9.0

### Installing and running

- **Windows installer (.msi).** Installs into a real folder (Program Files by default),
  adds Start menu entries (open in the browser, desktop app, stop the server, the
  folder) and asks how the server should start: only when opened, at sign-in, at boot
  (scheduled task) or as a Windows service that restarts if it stops. Upgrades keep
  the folder, the start mode and your files; `update.bat` fetches the new installer.
- **Linux installer (.run).** A self-extracting installer with an app-menu entry, a
  `customimagemanager` command, an uninstaller that keeps your library, and the same
  start modes (systemd user or system unit, crontab `@reboot`, or desktop autostart).
- **`service.py`.** One command for every install, portable ones included: `launch`
  (start hidden and open the browser), `stop`, `status`, `install --mode ...`, `remove`.
- **Portable builds** for Linux x86_64, Linux aarch64 and Windows: unpack and run, with
  their own Python and tools. They update themselves from the latest release.
- **Desktop app** (DearPyGui): the web page's layout in a native window, against a local
  or remote server. - Its really not ready yet. Use web for now.
- **Restart from Settings.** Settings > General > Restart server (admins) stops the server
  and its launcher starts it again with its usual steps, so a module enabled since gets its
  packages: run.sh, run.bat, Docker, `service.py` (systemd, the Windows service, the
  scheduled tasks) and the desktop app. The page reloads once the server is back. A server
  started as a bare `python manager.py` has no launcher to start it again, so the button
  says so instead.

### Libraries

- **Library sections**: music, movies, TV and books each own a top-level folder (public,
  plus one per user), kept out of the plain gallery and shown in their own tabs.
- **Movies** and **TV** modules: posters, fanart, `.nfo` metadata and subtitles in the
  Plex / Jellyfin layout.
- **Public libraries**: keep the public movies, TV, music and books folders in the
  layout Plex and Jellyfin read, and publish private items into them.
- **Reorganize** follows library sidecars: cover art, `folder.jpg`, artist pictures and
  `.cue` / `.log` / `.nfo` files move with their tracks, album or artist instead of
  being sent to "Unknown artist / Unknown album".
- **Webcomics**: follow webcomics and keep them as `.cbz` / `.epub` that grow with new pages.
- **Revision history**: upload new versions of a file, see who changed it and when, and
  restore any earlier version.
- **Motion and Live Photos** play, and keep their video through conversion.

### Music

- Lyrics: embedded and `.lrc` lyrics, shown in the player (synced lines highlight and
  seek) and in the track editor, with a "Find lyrics" action.
- The music pipeline includes audio embedding and lyrics, with progress bars for audio
  and text embedding.
- **Radio seasons**: holiday songs (Christmas, Halloween, Easter and more by default)
  play in the normal radio only in their season, and each season has a radio of its
  own. Seasons may overlap ("Winter" alongside "Christmas"); add your own with dates.

### People and faces

- The **"drawn / cartoon face" filter was removed**: it rejected dolls, statues and 3D
  models as often as drawings.
- "Not this person" now takes a face out of the person for good (its name is cleared,
  in the file too, and reclustering never puts it back).
- People settings were reworded and the duplicates shared with Faces were removed.

### Automation and AI

- **Task pipelines**: editable step graphs that modules run over batches of files. The
  **library pipeline** (automatic albums from trips, events, places and people, named
  by the LLM) runs on it.
- **Library chat** (KoboldCpp): chat with the library; the model can search, view and
  read files, and edits need approval.
- **Upscaling** with ESRGAN / Real-ESRGAN from the viewer and the bulk bar.
- **Model share**: phones and other devices download a YOLO model by name or class,
  optionally as ONNX / NCNN / TFLite.
- Model choices that belong to a model (Cheetah's package and runtime, the comic panel
  detector) moved to the Models tab.

### Metadata

- **Metadata editor**: GPS and dates for one file or many, lossless rotation and
  non-destructive crop.
- Hierarchical tags are **import-only**: a tag you type is never split on "/", and an
  imported path keeps a "/" inside a name.
- **Library sync** writes what only the database holds into the files and rebuilds the
  database from the files.

### Phones (CIM Family app)

- **Three ways to connect**, each on or off: the home network by IP address (found again
  when the router gives the server a new address), your own address that works from
  anywhere (a domain), and indirect (gateways and the DHT, no address needed). Gateways
  can be added on the phone.
- **Quick pairing**: a small QR code (the phone's normal camera opens the app with it),
  then matching words on both screens. The phone's key always reaches the server, so
  "file chunk 0 failed to authenticate" after a reinstall can't happen with new pairings;
  the app now says plainly when its key doesn't match and to pair again.
- Remote access without port forwarding (end-to-end encrypted), DHT bootstrapping, and
  a sealed v2 phone API (streaming, offline media, books, music).
- Phones act as the user account that paired them.

### Administration and security

- **Folder ownership and ACLs**: per-folder owners and access lists, an audit log, and
  pushing permissions to Windows / NFSv4 file systems.
- **Integrity checks**: missing, changed and corrupted files, wrong size metadata and
  broken sidecars, reported in Review.
- **Database backups**: verified periodic copies while the server is idle, with
  restore from Settings.
- **FTP / FTPS server** with the app's accounts.
- **Encoding** is a core module: lossless or lossy, quality, effort, video codec and
  bitrate for what uploads are stored as.
- The storage quota default is an admin setting (Settings > Users).
- The interface is translatable: every string is in `locales/` and the modules' own
  `locales/` folders.

### For module authors

- Modules follow `modules/README.md` throughout: no imports inside functions (optional
  packages are probed at the top with `optional_import`), no plugin imports core files
  (everything comes through `host`), settings are written with `host.set_config`.
- The core never requires an optional module. Gallery-dl's settings, the Dupes and
  Fetch header buttons, the editor's Similar button and the people review section now
  come from their modules: the header has a `header_tools` extension area, and
  `host.add_route(..., poll=True)` marks polled endpoints.
- New `host.core.module_loaded(id)` and `host.core.capability_denials()`; the metadata
  module publishes `metadata_readers`, and its `exif` / `xmp` services gained the JXL
  and sidecar helpers other modules used to import directly.


## 0.9.2:

### Bug fixes

- Fixed tagging in its own module, should resolve #5
- Fixed descriptions in its own module, also resolves #5
- When root disk is full, no longer loses files in the subdisks. All files write their hashes to the table and try to recover should their sidecar be destroyed.
- Fixed a bug in transport related to trusted endpoints
- Gallery-dl bug with cookies.txt not saving properly.
- Improved media type checking for books. Should find .epub named as .pdf now.
- Fixed the i18n for search module.
- Fix a bug with ORT by pinning a version.
- "Confirm all" (boxes) did nothing: its script was not loaded on the page.
- Description edits dont get lost
- Crop removed from non-images.
- rotate and location work on videos.
- several OSM issues.
- export offers formats based on open file type, not just image.
- Favorites works on every file.
- Kept originals are able to be viewed.
- fixed an issue with api key changes
- fixed an issue with invalid api key options
- FTP respects storage quota (this should be everything)
- Word documents keep formatting, tables and pictures in the reader.
- PDFs open as documents with selectable text and contents, and "convert all" no longer breaks them.
- Pictures show in converted books and unpacked EPUB folders.
- Comic text extraction runs, and stays with a book that is moved.
- Every book gets a valid embedding, wrongly marked ones are redone.
- Books that dont need Calibre are accepted without it.
- MOBI / AZW / AZW3 details come from the file and are written into it.
- Reading position and bookmarks sync both ways between devices, the phone app included.
- Reindexing books uses sidecar for extra data
- Comicinfo properly works.
- Properly support pdf and DOCX metadata for series info
- Book lookups download the cover into the book.
- TIFF and WebP files could lose metadata when using anything but the default color profiles.
- Switching files too fast could write metadata to wrong file.
- Dedup merge goes to trash, not gone.
- deleting files with the same name doesnt delete eachother. though this will likely need something to distinguish sidecars better in the future.
- book and comics tabs dont conflict and overwrite.
- editing a track number doesnt break the album total
- books found by scan works right now.
- media and peer share report invalid settings instead of silently failing.
- box changes report failures better.
- reclustering prefers the files over the database.
- Right pane sometimes saved to the next file. fixed.
- background actions have alerts.
- Sometimes image tools didnt work on 3+ files.
- Actions work on cbz per page.
- batch export as a zip for 200+.
- Dataset download failure fix.
- VLM actions fail when it cant reach the model.
- Kobo running doesnt prevent other jobs.
- 360 files actually work
- tv episode fix
- tv saving fix
- lack of music module works properly.
- icloud change import folder

### UI Changes

- Moved most of the UI features of modules into core and desktop to allow better dynamic generation of the UI from new modules. This should allow more modules to look the same on both the desktop app and the web app.
- Fixed some issues with the user badge.
- Set wider min sizes for some features to lessen bad widths.
- The "On this day" strip shortens its list of years to the first few and "+N more".
- Split generic components from task-specific components in editor ui and made the editor ui available for everything.
- Some basic edit tools moved to the new split editor tab.
- New generic "overlays" checkbox for all masks/boxes.
- Sync moved to Settings > Storage (Library sync), with its progress beside the button.
- The Trainer button left the AI tooling (the Trainer tab is still under More).
- The desktop app follows the same layout.
- **Actions**: every AI tool and preset runs from one place. The Edit tab's Actions section, the bulk bar and the comic reader show your starred actions as buttons and a picker for the rest (pick what it is about, then the action, then Run; the star adds it to your buttons). Pose, upscale, OCR, segment, barcodes, smart tag and quality rating are actions instead of loose buttons.
- Actions no longer need the vision LLM; only prompt presets and Smart tag do.
- Image tools as actions: posterize, color filters, adjust, blur, sharpen and auto contrast presets (Settings > Actions), saved as a new version or a copy. Rotate and the other quick tools stay single buttons.
- Favorites: the admin stars the actions everyone starts with, and each user can star their own.
- Settings > Actions is one list of every action with a star beside each. A preset's arrow opens just what its tool takes: a filter and its strength, the levels, or a prompt in a large box.
- Editor top shows the same common fields for all files.
- Files with no picture no longer keep previous file on screen.
- Upload less verbose when verbose not enabled.
- Fixed race conditions in search where typing too fast sometimes caused the first result to show up instead of the end result.
- storage tiering updated visuals


### New modules

- Video metadata: a module to handle metadata unique to videos, such as .nfo files, movie posters, actor lists, and subtitle files.
- Music metadata: a module to handle music files better. This module handles ID3 and similar metadata, as well as lyric files, as well as album art, artist art, and song art.
- Book metadata: a module to handle books. This handles mostly epub because some formats dont really work (plaintext) this does work with EXTH, docx core, and pdf info via xmp.
- Comic metadata: a module handling comics books. This works through comicinfo for comics.
- Lost and Found: a module that searches the tiered storage locations for unregistered files. This may happen if the database is lost/corrupted and the sidecar with the documentid is missing. This moves it to a lost and found and tries to restore from the file any metadata it can.
- Public Figures: a module to automatically download from wikidata notable public figures for use with tagging them as they appear (ie: movie posters, conventions, band photos, etc.)
- AccousticID: lookup by the song instead of the known metadata. Vastly better, but requires an api key.
- Some minor metasrc modules for extra lookup.
- Tagging module: properly handle tags, tag hierarchy, tag grouping, aliases, descriptions, etc.
- Boxes: moved boxes to a module to allow disabling boxes. turning it off prevents writing or reading boxes, existing ones should just be ignored (maintained in sidecars)
- Albums: moved albums out of core into a module, allows disabling albums as a feature if you are not using this for personal photos.


### Desktop client changes

- Module tabs show in proper order.
- Review tab support
- Right pane module tabs properly follow left pane and selected item.
- Controls/editor tab properly shows module added panes
- Desktop allows running module added widgets from trusted and encrypted linked servers. 
  - This requires first enabling an encrypted link, then enabling the trusted server setting.
  - A local install trusts modules in its own folder. This is so that installed modules (not remote) dont require manual intervention.
  - This does not apply to modules drawn using native UI features. (ie: draw a checkbox in a panel is native.) This only applies to modules that run custom features (ie: map is the only module that draws its own maps).
- Theming support, including the 3 palettes and the light/dark, as well as functional (kinda) layout themes
- Text should be supplied by server properly, rather than its own.
- Pairing words dont show in the status bar
- Desktop ui module tests
- Better support for masks
- 360 viewer support
- Live photo support
- A bunch of features for modules to display with that doesnt use arbitrary desktop support.
- Settings panel actually works properly now.
- Saved servers
- Search by a picture not on server
- Folder view and drag/drop, and folder settings.
- Fixed some issues with encryption and DHT linking. should now apply encryption if encrypted across http links, https links, and dht links (not just dht).
- Allows using local links directly more efficiently. 
- DPG draggable panes.

- EVENTUAL GOAL: the hope is that the ui toolkit in the core features is well enough developed that someone could make a KDE frontend and just make sure it can handle the functions without individual module support. Or a winforms frontend. Or an android tablet frontend that is full ui instead of the android app, which is limited to make it not unusable.

### Other changes

- Ratings: Ratings module was not fully handling ratings, ratings despite having a module was still throughout the core. Moved most of it to ratings module and used proper references.
- Some code hygeine.
- Bypassed native WAL for sqlite on shared disks. This is a best effort fix, shares disks (nfs/smb) are not recommended places to store your media. Please use a host disk and set the tiering to put files on the shared disks instead.
- Improved VLM tags (thanks @jabberjabberjabber) 
- Improved module translation, started keeping per-module changelogs.
- uploads improperly imported due to lost connection can be recovered better.
- Map can be used offline after initial download.
- Install changes: can set default admin.
- Ultralight can disable modules.
- Failed modules dont fail repeatedly anymore.
- Docker doesnt break app_config.json anymore.
- install full installs calibre.
- Storage can tier more files now, including moving backups off disk, originals, and so on.

### Jobs

- background jobs priority queue from 0 to 10. 
  - 0 is ui.
  - 1-4 is active jobs 
  - 5-9 is background jobs
  - 10 is laziest possible.
- improvements to model memory management
- models automatically unload.
- database connection limits to pause the job instead of dropping an update.
- database priority based on job priority.
- frontends (phone, desktop, web ui) wait less and get priority access.


### Security

- All secrets should properly be encrypted in transit and at rest.
- Support for CIM managing your SSL certificates
- Uploaded HTML books: scripts hidden in encoded links are removed, and opening the file directly (`/api/file`, share links, the cast receiver, the music stream) no longer runs its scripts.
- SVG pictures inside an EPUB are served sandboxed.
- The book reader shows a book's text in a sandboxed iframe with a strict content security policy.

### For module authors

- New button area `edit_tools` (the editor's Edit tab) for actions that change a file;
  `viewer_toggles` is for display controls only. `ai_tooling_links` is gone.
- `host.register_overlay(..., toggle="drawn")`: the layer is offered a toggle only while
  it draws over the file.
- `host.register_action(...)` / `host.register_action_kind(...)`: offer an action (or a
  kind of preset) through the actions module instead of an `ai_tools` / `gallery_bulk`
  button (see modules/README.md, "Actions"). `register_ai_actions` still works.
- `host.add_button(..., body={...})`: fixed fields sent with the button's request.
- Settings "rows" columns can take `width`, `multiline`, `number`, `type: "star"`, `detail`
  (in the row's panel, opened by an arrow) and `by` + `variants` (a column shaped by
  another column of the row); rows can be `locked`. `add_settings_field(value=fn)` for a
  field put together from several settings. `register_action_kind(option_label=,
  value={"kind": "textarea"})`.
- `common.guard_inline(resp)`: wrap the response of a route that shows a stored file, so an HTML or SVG file can't run scripts on this site.
- `host.add_config_key(..., secret=True)` for a password, key or token: encrypted on disk, never sent to a front end.
  `host.core.seal` / `unseal` for a secret in a table of your own. `common.clean_api_key` validates a key.
- New event `index.check` (`rel_path, size` -> a reason): keep a file a scan found out of the library.
- New event `file.restored` (`rel_path`): the trash module put a file back.
- `registerMediaMode({onLeave})`; `postSettings` answers `ok: false` and `refused` when the server did not take a value.
- `editorReady()`: whether the editor's fields hold the open file. Check it before changing `currentRegions`.
- The vision LLM's action routes moved to the actions module (old URLs still answer).
- The revisions service's `new_version(rel, src, comment)`; metadata `copy_embedded(...,
  orientation=)`.