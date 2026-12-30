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

## 1.1.0

- Word documents keep their formatting: headings, bold / italic and the like, links, lists, tables with merged cells, footnotes, centered text and pictures. python-docx is no longer needed.
- PDFs open as documents, not as comics: each page's text can be selected and copied over the picture, the PDF's outline is the table of contents, and the text is searched and embedded by page. The panel / OCR tools show only for a scan without text.
- Pictures show in books that Calibre converts for reading (MOBI, AZW, LIT, CHM...): the converted copy is kept in `.bookcache` and serves them. Pictures of unpacked EPUB folders show too, from the book's own folder only.
- Books read by an older version (Word documents, unpacked books, PDFs, converted books with missing pictures) are read again in the background after the next scan, and empty details of MOBI books are filled from the file.
- Comic text extraction runs: it uses the OCR model picked under Models > OCR and the picked panel model. It says why when the model fails, and an earlier run's error is no longer shown.
- Moving a book keeps its panels and page text; deleting one removes them, and rows left behind earlier are cleaned up at the next scan.
- A book counts as embedded only with a stored vector of the picked model. Books marked wrongly are embedded again, every book gets at least one passage (comics: their page text, else title, author and description), and re-embedding everything no longer just deletes the vectors.
- Without Calibre, books that don't need it are accepted: a file with a MOBI / LIT / DOC name that is really an EPUB, HTML, RTF, FB2, DOCX or PDF is read as what it is, and RTF counts as a format the reader opens. "Extract text" tries books again that were waiting for a missing program.
- The reading position and bookmarks are the same on every device while a book is open: the reader looks every 20 seconds and when its tab is shown again, goes to a newer position, and an old tab no longer overwrites it. The exact place in a chapter is restored.
- Lists, tables and heading sizes show in the reader for every format.
- New routes: `GET /api/books/sync`, `GET /api/books/text/<path>`, `POST /api/books/bookmarks/delete`. `POST /api/books/progress` takes `base` and works out a missing `locator` from `percent`.

## 1.1.1

- A re-index loses nothing: details that were only on the shelf are kept and written into the book file or its sidecar. Shelves of older versions are checked once, at the next scan.
- A book changed by another program (ComicTagger, calibre) shows its new title, authors, series and description; the shelf kept the old ones and wrote them back at the next edit.
- Ratings stored in book files are read.
- The shelf and gallery show a new cover at once.
- Service: `cover_state(rel)` and `set_cover(rel, picture)`. A cover set this way survives a re-index, also for formats without a place for one.

## 1.1.2

- Two devices saving their reading position at almost the same moment are told apart on Windows too; the older position could overwrite the newer one.

## 1.1.3

- Deleting a book moves it to the trash bin (while that module is on); a restored book is back on the shelf at once. A book that can't be deleted stays on the shelf.
- Books found by a scan get their own metadata and cover: the scan passed paths that the metadata reader took for library names, so it found nothing, used the file name as the title and drew a cover.
- Books an earlier scan got wrong are put right at the next scan. An EPUB or unpacked book whose own cover was covered by a drawn one gets it back when the book still holds a picture named cover.
- The Book tab saves only the fields that were changed, so it no longer writes old values over what the Comic tab, or the description above the tabs, saved.
- An edit still waiting for its autosave is saved to its own book when another one opens or the book is closed. A failed save says so.
- The controls tab no longer passes `mode_tab`, which follows from its `kinds` or its left tab.

## 1.1.4

- Reindex, Extract text, Embed, the comic analysis and the cover backfill are jobs (`book_index`, `book_extract`, `book_embed`, `comic_analysis`, `book_covers`) with a priority in Settings -> Stats & jobs; they pause between two books or pages for more urgent work.
- Regrouping genres is the job `book_genres`.
- Hashing books for the duplicate check saves each hash at once instead of keeping the database locked until the last book.

## 1.1.5

- Its browser copies are listed as such in Settings -> Storage.

## 1.1.6

- Search: a slow answer no longer replaces the results of a newer search.