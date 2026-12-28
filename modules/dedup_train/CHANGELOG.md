# dedup_train changelog

## 1.1.1

- Requires the dedup and trainer modules, which it uses.
- Load order: loads after dedup_cnn, dedup_cnn_audio, dedup_cnn_video and music when enabled (none of them is required).
- Building, benchmarking, activating and stopping need write on `tab.dedup_train`; the pane is gated on it (read-only without write).

## 1.1.2

- Training is a background job (`dedup_train`, `dedup_train_seq`, priority 5).
