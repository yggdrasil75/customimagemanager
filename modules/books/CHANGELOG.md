# books changelog

## 1.0.1

- Comic results appear in search only while the comics module is loaded.
- Load order: loads after embedding and tagging when enabled (none of them is required).
- The book editor (Book tab) and the shelf's Reindex / Extract / Embed bar need write on `tab.books`: a reader gets read-only fields, no writing buttons and no autosave; reading progress and bookmarks stay. Delete checks write on `tab.books` (it checked an unregistered key). Other modules' book tools (`registerBookTool`) are write-gated on their feature.

## 1.0.2

- The Book and Format controls tabs declare the entry kinds that show them (`kinds=("book",)`); the reader's media mode no longer names its tab in the script, it lands on the declared `book` tab. One declaration for every front end.

## 1.0.3

- Security: the sanitizer keeps only links that start with `http:`, `https:`, `mailto:` or `#`, checked the way a browser reads them, so an encoded `java&#x09;script:` link is dropped. Sections stored before this are cleaned when they are read; no re-extract needed.
- Security: a book's text is shown in a sandboxed iframe that runs no scripts, with a strict content security policy (`GET /api/books/frame`, `reader_frame.css`).
- Security: an SVG inside an EPUB is served sandboxed.
- Pictures a book links from other websites are no longer loaded (they told that site who is reading); pictures inside the book still show.
- Web links in a book open in a new tab. Links to another file of the book are plain text: they used to leave the app for a missing page.
