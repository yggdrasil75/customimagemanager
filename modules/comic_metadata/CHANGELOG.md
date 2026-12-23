# comic_metadata changelog

## 1.0.1

- A ComicInfo.xml that can't be read or parsed is never replaced by a new one; the write fails and says why.
- A ComicInfo.xml with a default namespace is edited in place instead of getting every element twice.
