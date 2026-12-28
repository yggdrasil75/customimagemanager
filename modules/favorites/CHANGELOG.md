# favorites changelog

## 1.0.1

- The heart of the open file is among the editor's file actions (`area:editor_actions`, the top of the editor, for every kind of file) instead of under the picture.

## 1.1.0

- Books, songs and other files that only their own library lists can be favorited (the click said "Favorited 0 files"), and they show in the Favorites view as their library draws them; so do movies and episodes.
- Their favorites survive a restart and come back from the files on a full sync.

## 1.1.1

- Rows are found by file through an index (every indexed, renamed or deleted file asks).
- A library sync writes each file's rows on its own, so other writers no longer wait while files are read.
