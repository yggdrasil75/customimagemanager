"""! @file
@brief Palette: Purple. Sets the accent variables of the core palette contract."""

MANIFEST = {
    "id":          "colors_purple",
    "name":        "Palette: Purple",
    "version":     "1.1.0",
    "description": "Violet accent with fuchsia and teal secondaries.",
    "core":        False,
    "requires":    ["theming"],
    "pip":         [],
    "assets":      [],
}


## @brief The palette as data (the theming core makes its CSS, light scheme included).
RAMPS = {
    "accent": ["#f5f3ff", "#ede9fe", "#ddd6fe", "#c4b5fd", "#a78bfa", "#8b5cf6", "#7c3aed", "#6d28d9", "#5b21b6", "#4c1d95", "#2e1065"],
    "accent2": ["#fdf4ff", "#fae8ff", "#f5d0fe", "#f0abfc", "#e879f9", "#d946ef", "#c026d3", "#a21caf", "#86198f", "#701a75", "#4a044e"],
    "accent3": ["#f0fdfa", "#ccfbf1", "#99f6e4", "#5eead4", "#2dd4bf", "#14b8a6", "#0d9488", "#0f766e", "#115e59", "#134e4a", "#042f2e"],
}


def register(host):
    theming = host.get_service("theming")
    if theming is None:
        return
    theming.register("palette", "purple", "Purple", description="Violet accent with fuchsia and teal secondaries.", default=False, ramps=RAMPS)
