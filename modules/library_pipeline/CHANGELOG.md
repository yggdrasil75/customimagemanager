# library_pipeline changelog

## 1.0.1

- Album steps use the albums service; with the albums module off, files are in no album and the album step reports that the module is off.
- Error messages are translated.

## 1.1.0

- The Review and bulk-bar buttons are declared (every front end runs the plan); the page runs `runLibrary()` / `runSelection()` through them and the script no longer registers buttons.

## 1.1.1

- A run is the job `library_pipeline` (live, priority 3) and pauses between two steps for more urgent work.
- The schedule is planned by the thread manager.
