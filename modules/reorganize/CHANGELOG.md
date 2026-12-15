# reorganize changelog

## 1.0.1

- The `album` / `albums` name tokens read the albums service (empty while it is off).
- Load order: loads after albums, books, people, rating and tagging when enabled (none of them is required).
- Run, Cancel, Undo and the bulk Reorganize button need write on `reorganize`; Preview stays for readers.
