# iqa_train changelog

## 1.0.1

- Requires the rating module: ratings come from the rating service instead of the `ratings` table.
- Error messages are translated.
- Load order: loads after tagging and trainer when enabled (none of them is required).

## 1.0.2

- Building and packing are the background job `iqa_train` (priority 5).
