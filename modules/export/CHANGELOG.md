# export changelog

## 1.0.1

- A jpg / png export embeds the XMP packet from the metadata service (`xmp_packet`) instead of reading the metadata package itself.
- Album export reads the album's files from the albums service; the album tools button appears only while the albums module is on.
- Export is a feature (`export`, Settings -> Users): the buttons and `/api/export` need read on it; an album or file the requester may not see is not exported.
