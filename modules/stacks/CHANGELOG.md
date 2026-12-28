# stacks changelog

## 1.0.1

- Album grouping and the albums of merged / split files come from the albums service (none while it is off).
- Load order: loads after albums, dedup and tagging when enabled (none of them is required).
- Stack selected, Rescan stacks and Split need write on `stacks` (the stack window's actions already did).

## 1.1.0

- Stack selected, Rescan, Open stack (only for a stacked file) and Split (only for an animated file) are declared buttons with messages; the desktop app gets a declared stack window.
- stacks.js no longer draws those buttons.

## 1.1.1

- Split is in the editor's Edit tab (button area `edit_tools`) instead of under the picture; Open stack stays under the picture.

## 1.1.2

- The stack window offers each member's kept original.

## 1.1.3

- The desktop panel no longer says it is desktop-only; being named with `desktop=` says so.

## 1.1.4

- Rescans run at priority 5.
- A library sync reads the files before it locks the database.
