# auth changelog

## 1.0.1

- Changing a password with an API key answers properly instead of failing with a 500, and signs out every session of the account (the key's request has none of its own to keep).

## 1.0.2

- Password hashing threads come from the thread manager.
- A user's sessions are found through an index (signing out everywhere, deleting a user).
