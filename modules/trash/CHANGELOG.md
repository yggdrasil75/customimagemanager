# trash changelog

## 1.0.1

- The bin record no longer keeps a snapshot of the file's tags (the `tags` column): tags travel in the sidecar, so a restored file keeps them.

## 1.0.2

- Event `file.restored` (`rel_path`), so modules with an index of their own take a restored file back.
- Books and dedup merges use the bin too.
