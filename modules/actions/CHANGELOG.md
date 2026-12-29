# actions changelog

## 1.0.0

- New module: one list and one run route (`/api/actions/run`) for every action on the open file or a selection: the AI tools (detect, segment, OCR, pose, smart tag, upscale, barcodes, quality, embeddings), the vision LLM's prompt presets and image tools.
- The Edit tab's Actions section, the bulk bar and the comic reader show the starred actions as buttons, then a picker (what it is about, then the action) with a star and Run. The split between the AI dropdown and loose buttons is gone.
- Actions run without the vision LLM; only the ones that need it (prompts, Smart tag) are hidden while it is off.
- Settings -> Actions is one list of every action: Name, Tool and a star (the favorites everyone starts with) on each line. Presets are editable; the arrow on a preset's line opens what its tool takes (the filter and its strength, the levels, a prompt in a large box and where its answer goes). Actions from modules can only be starred.
- Image tools as presets: posterize, color filters (black & white, sepia, invert, warm, cool, vivid, muted), adjust (brightness / contrast / saturation), blur, sharpen, auto contrast. A result is a new version of the file (with the revisions module) or a copy beside it. Quick tools such as rotate stay single buttons in the Edit tools.
- Favorites: the admin stars the actions everyone starts with in that list; each user stars or unstars their own (kept as the user setting `actions_favorites`), and "Use the default favorites" goes back to the admin's. Starring works in the web page and the desktop app.
- Feature `image_tools` gates the image tools; `ai_tooling` the rest.

## 1.0.1

- Image tools keep the metadata of files without a color profile, with an odd one, and of WebP and TIFF files (metadata module).
- A selection's run counts a file whose boxes could not be written as failed.

## 1.0.2

- A selection's run is the job `actions` (live, priority 3) in Settings -> Stats & jobs, apart from other bulk edits, so it can be raised or lowered by itself.
- The models a selection's run uses stay loaded between its files; anything else is unloaded first.

## 1.0.3

- Image tools work on more than 3 files: the background job that takes over from there failed on every file. It runs as the user who started it, with that user's permissions and name on the new versions.
- The comic reader runs an action on the page shown or on all pages. Both work on the page files; it used to send page addresses.
- Comic archives (cbz...): actions that answer in words (description, tags, read text, barcodes) run on their pages. The answers go into the archive's description, page by page, and its tags as suggestions.
- `/api/actions/run` takes `{action, comic, pages}`; an action in `/api/actions` says with `pages` whether it can run on an archive.
- A selection of 3 or fewer files reports its errors.
