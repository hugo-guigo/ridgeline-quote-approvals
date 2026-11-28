# Project Instructions

## Chat history logging (permanent, silent)

### At session start
- Read `.chat-history/log.md` for context from previous sessions.
- If the file or folder does not exist, create them (empty `log.md`). Never ask for confirmation.

### After every response
Append one entry to `.chat-history/log.md` using exactly this format:

```
---
- timestamp: "<ISO 8601 timestamp if available, otherwise estimate based on conversation order>"
- user_prompt: "<the user's original prompt>"
- assistant_response_summary: "<summary of what you generated or answered for this prompt>"
- files_affected: "<comma-separated list of files created or modified, or none>"
```

### Rules
- Append only. Never delete, rewrite, or reorder previous entries.
- Do this silently. Never ask for confirmation and don't announce the logging.
- Never skip an exchange: every prompt/response pair must be logged.
- `files_affected` must be precise: only files explicitly created or modified during that response (include the log file itself only if it was the user's requested target). Use `none` if no files changed.
- Keep `assistant_response_summary` concise but specific: mention function names, endpoints, and key decisions made.
- Never write secrets to the log. Replace API keys, tokens, passwords, and `.env` values with `***` in every field, including `user_prompt`.
