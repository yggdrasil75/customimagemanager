# metasrc_isbndb changelog

## 1.0.1

- The API key is never sent to the browser or the desktop app again (the box says that one is saved; type to replace it, Remove clears it) and is encrypted in app_config.json.
- A key is trimmed, an empty one is the default (none), and one with spaces or line breaks in it is refused.

## 1.0.2

- Searches with spaces or special characters work: the text is encoded in the address.
- An unknown ISBN is "no matches", not an error.
- Results with missing authors, subjects or a numeric date no longer break the lookup; dates are cut to the day and markup is removed from descriptions.
- Results carry their cover.
