# auth changelog

## 1.0.1

- Changing a password with an API key answers properly instead of failing with a 500, and signs out every session of the account (the key's request has none of its own to keep).
