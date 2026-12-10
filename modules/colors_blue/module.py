"""! @file
@brief Palette: Blue. Sets the accent variables of the core palette contract."""

MANIFEST = {
    "id":          "colors_blue",
    "name":        "Palette: Blue",
    "version":     "1.1.0",
    "description": "The original blue / indigo / sky palette.",
    "core":        False,
    "requires":    ["theming"],
    "pip":         [],
    "assets":      [],
}


## @brief The palette as data (the theming core makes its CSS, light scheme included).
RAMPS = {
    "accent": ["#eff6ff", "#dbeafe", "#bfdbfe", "#93c5fd", "#60a5fa", "#3b82f6", "#2563eb", "#1d4ed8", "#1e40af", "#1e3a8a", "#172554"],
    "accent2": ["#eef2ff", "#e0e7ff", "#c7d2fe", "#a5b4fc", "#818cf8", "#6366f1", "#4f46e5", "#4338ca", "#3730a3", "#312e81", "#1e1b4b"],
    "accent3": ["#f0f9ff", "#e0f2fe", "#bae6fd", "#7dd3fc", "#38bdf8", "#0ea5e9", "#0284c7", "#0369a1", "#075985", "#0c4a6e", "#082f49"],
}


def register(host):
    theming = host.get_service("theming")
    if theming is None:
        return
    theming.register("palette", "blue", "Blue", description="The original blue / indigo / sky palette.", default=True, ramps=RAMPS)
