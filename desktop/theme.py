"""! @file
@brief The window's look from the server's theming (GET /api/theme); no GUI.

The page keys its stylesheet off body[data-palette] / [data-scheme] / [data-layout]; the
window has no stylesheet, so it reads the same choices as data:
  - the palette: its ramps (theming.register(..., ramps=)) colour the window's accents and
    the declared buttons' variants (theming.css .cim-btn-<variant>), with the page's
    defaults for the roles a palette leaves out (gray, ok, warn, danger);
  - the scheme: light inverts the ramps as the page's light scheme does
    (modules/theming/gen_palette_light.py); "auto" is dark here (no browser to ask);
  - the layout: its desktop spec (theming.register(..., desktop=)), see layout().
"""

SHADES = (50, 100, 200, 300, 400, 500, 600, 700, 800, 900, 950)

## @brief The page's colours for roles a palette does not set (Tailwind's, as theming.css).
DEFAULT_RAMPS = {
    "gray": ["#f9fafb", "#f3f4f6", "#e5e7eb", "#d1d5db", "#9ca3af", "#6b7280", "#4b5563", "#374151",
             "#1f2937", "#111827", "#030712"],
    "accent": ["#eff6ff", "#dbeafe", "#bfdbfe", "#93c5fd", "#60a5fa", "#3b82f6", "#2563eb", "#1d4ed8",
               "#1e40af", "#1e3a8a", "#172554"],
    "accent2": ["#eef2ff", "#e0e7ff", "#c7d2fe", "#a5b4fc", "#818cf8", "#6366f1", "#4f46e5", "#4338ca",
                "#3730a3", "#312e81", "#1e1b4b"],
    "accent3": ["#f0f9ff", "#e0f2fe", "#bae6fd", "#7dd3fc", "#38bdf8", "#0ea5e9", "#0284c7", "#0369a1",
                "#075985", "#0c4a6e", "#082f49"],
    "ok": ["#f0fdf4", "#dcfce7", "#bbf7d0", "#86efac", "#4ade80", "#22c55e", "#16a34a", "#15803d",
           "#166534", "#14532d", "#052e16"],
    "warn": ["#fffbeb", "#fef3c7", "#fde68a", "#fcd34d", "#fbbf24", "#f59e0b", "#d97706", "#b45309",
             "#92400e", "#78350f", "#451a03"],
    "danger": ["#fef2f2", "#fee2e2", "#fecaca", "#fca5a5", "#f87171", "#ef4444", "#dc2626", "#b91c1c",
               "#991b1b", "#7f1d1d", "#450a0a"],
}

## @brief A declared button's variant -> the ramp it is filled from (theming.css cim-btn-*).
VARIANT_ROLE = {"primary": "accent", "secondary": "accent2", "tertiary": "accent3", "ok": "ok",
                "success": "ok", "warn": "warn", "danger": "danger", "neutral": "gray",
                # the old names (cimButton accepts both)
                "accent": "accent", "accent2": "accent2", "accent3": "accent3", "green": "ok",
                "amber": "warn", "red": "danger", "gray": "gray"}

## @brief The full window, as before layouts had a desktop spec.
DEFAULT_LAYOUT = {"columns": "all", "left_tabs": None, "hide": [], "meta": "controls", "scale": 1.0}


def rgb(hexstr):
    """! @brief "#rrggbb" -> (r, g, b)."""
    h = hexstr.lstrip("#")
    return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))


def _ramp(vals):
    return {sh: rgb(v) for sh, v in zip(SHADES, vals)}


class Look:
    """! @brief The resolved palette (role -> shade -> (r, g, b)), scheme and layout."""

    def __init__(self, payload=None):
        payload = payload or {}
        sel = payload.get("selected") or {}
        themes = payload.get("themes") or {}
        self.palette_id = sel.get("palette") or ""
        self.layout_id = sel.get("layout") or ""
        self.scheme = "light" if sel.get("scheme") == "light" else "dark"
        pal = next((t for t in themes.get("palette", []) if t.get("id") == self.palette_id), {})
        ramps = dict(DEFAULT_RAMPS)
        ramps.update(pal.get("ramps") or {})
        self.ramps = {role: _ramp(vals) for role, vals in ramps.items()}
        self.fills = self.ramps            # buttons keep their dark-scheme fills (the page's do)
        if self.scheme == "light":
            # the page's light scheme reads every ramp back to front (50 <-> 950, ...)
            self.ramps = {role: {sh: r[SHADES[len(SHADES) - 1 - i]] for i, sh in enumerate(SHADES)}
                          for role, r in self.ramps.items()}
        lay = next((t for t in themes.get("layout", []) if t.get("id") == self.layout_id), {})
        self.layout = dict(DEFAULT_LAYOUT, **(lay.get("desktop") or {}))
        self.layout["hide"] = set(self.layout.get("hide") or ())

    def c(self, role, shade, alpha=None):
        """! @brief A colour of the palette: (r, g, b) or (r, g, b, alpha)."""
        col = self.ramps.get(role, self.ramps["gray"])[shade]
        return col if alpha is None else (*col, alpha)

    def storage(self, color, shade=None):
        """! @brief The color of a storage section, or of a part of it (tiering.STORAGE_GROUPS;
        static/tiers.js _storageColor).
        @param color  {"base": "#rrggbb", "role", "shade"}: a shade of a ramp, else the base.
        @param shade  ("#rrggbb", percent) mixed into it."""
        base = self.c(color["role"], color["shade"]) if color.get("role") else rgb(color["base"])
        if not shade:
            return base
        mix, part = rgb(shade[0]), shade[1] / 100
        return tuple(round(b + (m - b) * part) for b, m in zip(base, mix))

    def fill(self, role, shade):
        """! @brief A button fill: the dark-scheme ramp in either scheme, as theming.css keeps
        white text on a 700 fill when the page is light."""
        return self.fills.get(role, self.fills["gray"])[shade]

    def variant(self, name):
        """! @brief (fill, hover, active, text) of a declared button's variant (theming.css:
        the 700 shade, 600 on hover; neutral is gray 700 / 600 with gray 200 text, which the
        light scheme turns pale like every gray)."""
        role = VARIANT_ROLE.get(name or "secondary", "accent2")
        if role == "gray":
            return self.c("gray", 700), self.c("gray", 600), self.c("gray", 500), self.c("gray", 200)
        return self.fill(role, 700), self.fill(role, 600), self.fill(role, 500), (255, 255, 255)

    def ui(self):
        """! @brief The window's named colours (app.css / theming.css counterparts)."""
        return {
            "window": self.c("gray", 900), "child": self.c("gray", 800), "frame": self.c("gray", 700),
            "frame_hover": self.c("gray", 600), "button": self.c("gray", 700),
            "button_hover": self.c("gray", 600), "button_active": self.c("gray", 500),
            "text": self.c("gray", 100), "muted": self.c("gray", 400), "border": self.c("gray", 700),
            "accent": self.c("accent", 500), "accent_text": self.c("accent", 400),
            "header": self.c("accent", 600, 120), "header_hover": self.c("accent", 600, 170),
            "tab": self.c("gray", 800), "tab_hover": self.c("gray", 700), "tab_active": self.c("accent", 700),
            "check": self.c("accent", 400), "grab": self.c("accent", 500),
            "title": self.c("accent", 400), "ai_title": self.c("accent2", 400),
            "current": self.c("accent", 500, 255), "hover": self.c("accent", 400, 255),
            "multi": self.c("ok", 500, 255), "tile": self.c("gray", 800, 255),
            "ok": self.c("ok", 400), "warn": self.c("warn", 300), "err": self.c("danger", 400),
        }

    def hidden(self, part):
        """! @brief True when the layout leaves `part` out (theming DESKTOP_HIDE)."""
        return part in self.layout["hide"]

    def tab_shown(self, tab_id):
        """! @brief True when the layout shows the left tab `tab_id`."""
        keep = self.layout.get("left_tabs")
        if tab_id == "review" and self.hidden("review"):
            return False
        return keep is None or tab_id in keep

    @property
    def gallery_only(self):
        """! @brief The gallery fills the window; a file opens over it (Simple, Intermediate)."""
        return self.layout.get("columns") == "gallery"