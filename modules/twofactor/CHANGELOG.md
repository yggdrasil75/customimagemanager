# twofactor changelog

## 1.0.1

- Typing a character that is not ASCII into the code field is ignored instead of failing the sign-in with a 500.
- The authenticator secrets are encrypted in the database (existing ones at the next start). Without secret.key (beside app_config.json) only backup codes and an admin's reset still work.
