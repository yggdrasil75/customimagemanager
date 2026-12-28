# metasrc changelog

## 1.0.1

- Music and book lookups start from empty current values while the music or books module is off.
- Error and status messages are translated.
- Load order: loads after books, map and tagging when enabled (none of them is required).
- A reader (read on `metasrc`) can look candidates up; Use needs write.

## 1.1.0

- The picture's Lookup is a declared button; the page opens its dialog (`metasrcOpen('photo')`), the desktop app a declared one. Applying a result answers with a message and re-reads the file.

## 1.2.0

- Book covers: applying a result downloads its cover and puts it into the book when it has none of its own (always with "overwrite"). PDFs and comics keep their first page. Only addresses that a source returned are fetched.
- Text typed into a book lookup is searched for; the book's stored ISBN was used instead whatever was typed. A typed ISBN is recognized with spaces, dashes or an "ISBN" prefix.
- A stored ISBN that a source does not know falls back to title and author.
- New identifiers are added to the ones the book has instead of being skipped or replacing them all.
- Registry: `http_image(url)`; the book field `cover` (an image URL).

## 1.2.1

- The desktop panel no longer says it is desktop-only; being named with `desktop=` says so.

## 1.2.2

- Lookups that run side by side use the calling job's threads.
