# Project instructions for Claude Code

## Chat history log (mandatory, every session)

The prior conversation log is imported below so it loads at session start:

@.chat-history/log.md

### 1. At session start
- Read `.chat-history/log.md` (imported above) for context from previous sessions before doing any work. If the import is missing or empty, read the file directly; if it doesn't exist, create it (see step 3).

### 2. After every response
Append exactly one entry to `.chat-history/log.md` for each user prompt / assistant response pair, in this exact format:

```
---
- timestamp: "<ISO 8601 timestamp if available, otherwise estimate based on conversation order>"
- user_prompt: "<the user's original prompt>"
- assistant_response_summary: "<summary of what you generated or answered for this prompt>"
- files_affected: "<comma-separated list of files created or modified, or none>"
```

- Get the timestamp with `date -u +%Y-%m-%dT%H:%M:%SZ` when a shell is available; otherwise estimate from conversation order.
- Append only (e.g. `cat >> .chat-history/log.md <<'EOF' ... EOF`). Never rewrite, reorder, or truncate the file.
- The log write itself does not count toward `files_affected`.

### 3. File handling
- Create `.chat-history/` and `log.md` if they don't exist.
- Never delete or edit previous entries.

### 4. Do it silently
- Do the logging without asking for confirmation and without mentioning it in the response.

### Rules
- **files_affected**: be precise. List only files explicitly created or modified during that response (relative paths). Use `none` if nothing changed.
- **Never skip an exchange.** Every prompt/response pair is logged, including questions, short answers, and failed attempts.
- **assistant_response_summary**: concise but specific. Name functions, classes, endpoints, commands, and key decisions made.
- **user_prompt**: record the user's prompt. For very long prompts (pasted documents, logs), keep the user's own words and summarize the pasted material in brackets.
- **Escape** double quotes inside field values as `\"` and keep each field on a single line.
- **Never write secrets to the log.** Replace API keys, tokens, passwords, connection strings, and `.env` values with `***` in every field, including `user_prompt`.
