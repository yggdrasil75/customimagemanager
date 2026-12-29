# export changelog

## 1.0.1

- A jpg / png export embeds the XMP packet from the metadata service (`xmp_packet`) instead of reading the metadata package itself.
- Album export reads the album's files from the albums service; the album tools button appears only while the albums module is on.
- Export is a feature (`export`, Settings -> Users): the buttons and `/api/export` need read on it; an album or file the requester may not see is not exported.

## 1.0.2

- The file's Export button is among the editor's file actions (button area `editor_actions`, the top of the editor, for every kind of file) instead of under the picture.

## 1.1.0

- The format list follows the open file's type: jpg / png / jxl+xmp for a picture, mp4 / webm for a video, mp3 / flac for a song, epub / pdf for a book (with calibre), and original / as stored for all. In a mixed selection, a file the format is not for goes out as stored.
- original is the true original when one is kept (the camera raw, the file before a re-encode or an upscale, its first version); as stored is the library's file.

## 1.1.1

- A zip can hold any number of files; more than 200 failed.
- Files of the same name from different folders all get into the zip (numbered); only one was left after unpacking.
- The zip is built on disk instead of in memory.
