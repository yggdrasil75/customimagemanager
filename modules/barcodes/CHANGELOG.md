# barcodes changelog

## 1.0.1

- Uses the shared `common.iou_center` for box overlap.
- The scan failure note is translated.
- Load order: loads after boxes when enabled (none of them is required).

## 1.1.0

- Scan barcodes is an action (group Analysis, starred by default), so a selection can be scanned too; the scan is one function (`scan_fields`) shared by the route and the action.
