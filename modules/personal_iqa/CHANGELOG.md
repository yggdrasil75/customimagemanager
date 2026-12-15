# personal_iqa changelog

## 1.0.1

- Ratings come from the rating service instead of the `ratings` table; face features are skipped while the people module is off.
- Tag names come from the tagging service's `leaves`.
- Load order: loads after people, pose and tagging when enabled (none of them is required).
- `/api/personal_iqa/status` needs read on `ai.iqa`, like the Settings block that reads it.
