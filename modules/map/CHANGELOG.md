# map changelog

## 1.1.1

- The editor's minimap sits after the editor's module fields (`editor_fields`, where the albums module's strip now is) instead of the removed album chips.

## 1.2.0

- Map tiles come through this server and are kept there (`.cim/map/tiles.db`): a tile is fetched from the tile server once, asked for again when it goes stale, and still shown without a connection.
- Offline map (Settings -> Map): download OpenStreetMap data for the whole world in outline and for the places your photos were taken at street level, by hand or kept updated automatically. It shows when there is no connection, or always.
- `CIMMap.addTiles(map)` puts the same tiles on another module's Leaflet map.

## 1.2.1

- The position scan, the places sweep and the approximate positions are background jobs (`map_scan`, `map_sync`, `map_approx`, priority 7) that pause between files.
- The offline map download is the job `map_offline` (background, priority 5; its update check `map_offline_update`): it pauses between batches of tiles.
- Tiles are downloaded before the tile database is locked, and places are read from and written to the files before the library's is.
