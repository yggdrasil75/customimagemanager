# book_metadata changelog

## 1.1.0

- MOBI, AZW and AZW3: details are read from the file's own header; the XMP sidecar only adds what the header does not say (the series). The language is read, and names in older encodings read correctly.
- Edits of these books are written into the file (both headers of a combined MOBI / KF8 file) and into the sidecar. A copy-protected book is never changed: its edits stay in the sidecar and are read from there.
- An edit made before this version is in the sidecar only: where the file says something else, the file wins the next time it is read.
