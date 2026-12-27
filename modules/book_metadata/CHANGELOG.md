# book_metadata changelog

## 1.1.0

- MOBI, AZW and AZW3: details are read from the file's own header; the XMP sidecar only adds what the header does not say (the series). The language is read, and names in older encodings read correctly.
- Edits of these books are written into the file (both headers of a combined MOBI / KF8 file) and into the sidecar. A copy-protected book is never changed: its edits stay in the sidecar and are read from there.
- An edit made before this version is in the sidecar only: where the file says something else, the file wins the next time it is read.

## 1.2.0

- Every write is read back. A field the file does not give back (its format has no place for it, or the file can't be written: a password-protected PDF, an HTML file without a head) is kept in the book's XMP sidecar and read from there. When another program changes that field in the file, the file wins.
- PDF: the series and its number are also written and read the way calibre stores them. `&` and `<` in the publisher, series and source read back correctly (they came back as `&amp;` and grew with every save).
- DOCX: publisher, date, ISBN, rating, series number and source are written, as custom properties (Word: File > Info > Properties > Advanced > Custom). A document without a properties part gets one that Word recognizes.
- Comic archives: only the fields that changed are written, so a Number like "Annual 2", a rating of 4.5, the art credits or a month without a year are no longer wiped by an unrelated edit.
- An edit no longer clears a value that the file has and the shelf did not know, such as its rating.
- MOBI / AZW3: the book's own cover is read.
- FB2 and unpacked books: the cover the book names is read, not just the first picture or `cover.jpg`.
- Service: `set_cover(abs, fmt, jpeg)` replaces a book's cover (EPUB, OPF folder, FB2, DOCX, and MOBI / AZW3 that have one); the writer's result has `stored`.

## 1.2.1

- A path relative to the server's folder (`media/books/a.epub`) names the book it points to; it was looked up inside the library and read as a book without metadata.
- Service: `own_cover(abs, fmt)`, the cover an EPUB or unpacked book came with.
