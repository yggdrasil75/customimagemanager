"""! @file
@brief Palette: Orange. Sets the accent variables of the core palette contract."""

MANIFEST = {
    "id":          "colors_orange",
    "name":        "Palette: Orange",
    "version":     "1.1.0",
    "description": "Orange accent with amber and rose secondaries.",
    "core":        False,
    "requires":    ["theming"],
    "pip":         [],
    "assets":      [],
}


## @brief The palette as data (the theming core makes its CSS, light scheme included).
RAMPS = {
    "accent": ["#fff7ed", "#ffedd5", "#fed7aa", "#fdba74", "#fb923c", "#f97316", "#ea580c", "#c2410c", "#9a3412", "#7c2d12", "#431407"],
    "accent2": ["#fffbeb", "#fef3c7", "#fde68a", "#fcd34d", "#fbbf24", "#f59e0b", "#d97706", "#b45309", "#92400e", "#78350f", "#451a03"],
    "accent3": ["#fff1f2", "#ffe4e6", "#fecdd3", "#fda4af", "#fb7185", "#f43f5e", "#e11d48", "#be123c", "#9f1239", "#881337", "#4c0519"],
}


def register(host):
    theming = host.get_service("theming")
    if theming is None:
        return
    theming.register("palette", "orange", "Orange", description="Orange accent with amber and rose secondaries.", default=False, ramps=RAMPS)
