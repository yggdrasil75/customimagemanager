# faces changelog

## 1.0.1

- Uses the shared `common.iou_center` for box overlap.
- `/api/face_models` needs read on `settings.models`.

## 1.0.2

- Face detection, embedding and landmark calls of other modules go through the model broker. YuNet loads through the model registry.
