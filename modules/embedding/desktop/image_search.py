"""! @file
@brief Search by a picture in the desktop window: the page's image_search.js. A button in the
gallery's toolbar picks a picture from this computer; the library, most alike first, takes the
place of the listing. For the open file there is the Similar button.
"""

import os

import dearpygui.dearpygui as dpg

import upload
from desktop import schema

URL = "/api/embedding/search_image"
TOP_K = 60
DIALOG = "embedding_search_dialog"


def t(key, default, **params):
    """! @brief This module's text `key` (embedding.ui.is.*)."""
    return schema.t("embedding.ui.is." + key, default, **params)


def search(client, path):
    """! @brief Rank the library against the picture at `path`.
    @return the route's reply ({"success", "files"} or {"success": False, "error"})."""
    form = upload.StreamingMultipart({"top_k": TOP_K}, "file", path, os.path.basename(path))
    status, reply = client.request("POST", URL, form.read(), {"Content-Type": form.content_type}, timeout=300)
    return reply or {"success": False, "error": "HTTP {}".format(status)}


def pick(app):
    """! @brief Ask for a picture, search with it and list what is like it."""
    def done(d):
        """! @brief Show the result, or why there is none."""
        if not d.get("success"):
            app.notify(d.get("error") or t("failed", "Image search failed."), (248, 113, 113))
            return
        files = d.get("files") or []
        app.gallery.show_files(files)
        app.notify(t("matches", "{n} matching picture(s) - best first.", n=len(files)) if files
                   else t("no_matches", "No matching pictures."))

    def chosen(_sender, data):
        """! @brief The dialog's answer."""
        path = next(iter((data.get("selections") or {}).values()), None)
        if path:
            app.notify(t("searching", "Searching..."))
            app.bg(lambda: search(app.client, path), done)

    if dpg.does_item_exist(DIALOG):
        dpg.delete_item(DIALOG)
    with dpg.file_dialog(tag=DIALOG, label=t("btn", "Search by image"), width=760, height=480, modal=True,
                         callback=chosen):
        dpg.add_file_extension("Pictures{.jpg,.jpeg,.png,.webp,.bmp,.gif,.jxl,.heic,.heif,.avif,.tif,.tiff}")
        dpg.add_file_extension(".*")


def register(ext):
    """! @brief The button, for who may search by a picture."""
    def build(app, parent):
        """! @brief Draw the button into the toolbar."""
        if app.may("tab.review"):
            dpg.add_button(label=t("btn", "Search by image"), small=True, parent=parent, callback=lambda: pick(app))
    ext.area("gallery_tools", build)
