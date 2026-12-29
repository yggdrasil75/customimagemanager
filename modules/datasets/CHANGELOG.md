# datasets changelog

## 1.1.1

- The Hugging Face token and the Kaggle key: each is never sent to the browser or the desktop app again (the box says that one is saved; type to replace it, Remove clears it) and is encrypted in app_config.json.
- A key is trimmed, an empty one is the default (none), and one with spaces or line breaks in it is refused.

## 1.1.2

- A download that ends before the expected size fails instead of being unpacked and marked as done.
- The list shows a dataset as downloaded only when its last fetch ran to the end.
