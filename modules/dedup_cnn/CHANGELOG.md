# dedup_cnn changelog

## 1.0.1

- HEURDU and its CLIP backbone load through the model registry and broker: they share the memory budget, are listed in Stats & jobs, and unload when idle.
