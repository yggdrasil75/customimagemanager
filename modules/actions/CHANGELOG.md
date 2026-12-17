# actions changelog

## 1.0.0

- New module: one list and one run route (`/api/actions/run`) for every action on the open file or a selection: the AI tools (detect, segment, OCR, pose, smart tag, upscale, barcodes, quality, embeddings), the vision LLM's prompt presets and image tools.
- The Edit tab's Actions section, the bulk bar and the comic reader show the starred actions as buttons, then a picker (what it is about, then the action) with a star and Run. The split between the AI dropdown and loose buttons is gone.
- Actions run without the vision LLM; only the ones that need it (prompts, Smart tag) are hidden while it is off.
- Image tools as presets (Settings -> Actions -> Presets): posterize, color filters (black & white, sepia, invert, warm, cool, vivid, muted), adjust (brightness / contrast / saturation), blur, sharpen, auto contrast. A result is a new version of the file (with the revisions module) or a copy beside it. Quick tools such as rotate stay single buttons in the Edit tools.
- Favorites: the admin picks the list everyone starts with (Settings -> Actions); each user stars or unstars their own (kept as the user setting `actions_favorites`). Starring works in the web page and the desktop app.
- Feature `image_tools` gates the image tools; `ai_tooling` the rest.
