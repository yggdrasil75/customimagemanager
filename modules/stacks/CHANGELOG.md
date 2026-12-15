# stacks changelog

## 1.0.1

- Album grouping and the albums of merged / split files come from the albums service (none while it is off).
- Load order: loads after albums, dedup and tagging when enabled (none of them is required).
- Stack selected, Rescan stacks and Split need write on `stacks` (the stack window's actions already did).
