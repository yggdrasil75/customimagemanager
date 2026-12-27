# ocr changelog

## 1.0.1

- Notes and error messages are translated.
- Load order: loads after boxes when enabled (none of them is required).
- The OCR action stores its text lines as regions through the boxes service, so a re-run no longer piles up copies.
- With the boxes module off only the per-line regions are skipped: the text still goes to the description and the file gets the `text` tag suggestion through the tagging module (the action target directly, the OCR button through the editor), and the button no longer hands the editor regions it would save.

## 1.1.0

- Read text is an action (group Text (OCR), starred by default): it runs without the vision LLM, on a file or a selection; the OCR button in the AI tooling is gone.

## 1.1.1

- Text boxes that could not be written are reported as a failure.
