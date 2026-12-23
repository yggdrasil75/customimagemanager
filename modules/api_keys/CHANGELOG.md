# api_keys changelog

## 1.0.1

- Error messages are translated.
- Managing one's keys is a feature (`api_keys`, read lists, write creates / revokes); the routes and the Settings panel are gated on it, and Create needs write.

## 1.0.2

- Creating a key checks every field: an expiry that is no number of days, negative or past 100 years, an unknown scope, and permissions that leave the key able to do nothing are refused with a message (some were a 500). An empty scope is "all", an empty expiry is never.
