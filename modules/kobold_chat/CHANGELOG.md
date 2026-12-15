# kobold_chat changelog

## 1.0.1

- The album tools use the albums service and are offered only while the albums module is on.
- Setting a description goes through the metadata service without a fallback.
- Load order: loads after albums, books, embedding, ownership, reorganize and tagging when enabled (none of them is required).
