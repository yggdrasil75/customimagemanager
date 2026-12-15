# books changelog

## 1.0.1

- Comic results appear in search only while the comics module is loaded.
- Load order: loads after embedding and tagging when enabled (none of them is required).
- The book editor (Book tab) and the shelf's Reindex / Extract / Embed bar need write on `tab.books`: a reader gets read-only fields, no writing buttons and no autosave; reading progress and bookmarks stay. Delete checks write on `tab.books` (it checked an unregistered key). Other modules' book tools (`registerBookTool`) are write-gated on their feature.
