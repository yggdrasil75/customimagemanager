# vlm changelog

## 1.2.1

- Descriptions are appended through the metadata service without a fallback.
- American spelling (normalized).
- Load order: loads after boxes, books and tagging when enabled (none of them is required).
- The `regions` action target adds boxes through the boxes service (an overlapping box fills the existing region) and new class names with `add_classes` instead of editing the class list; with the boxes module off it writes no regions (logged), the picker gets none with a note and a bulk run's reply carries the note.
- The bulk and comic Run AI controls need write on `ai.llm`; the dead per-file `runLLM` script is gone; the flag note is translated.
