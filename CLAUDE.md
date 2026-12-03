# Project instructions

## Chat history logging (mandatory, every session)

1. **At the start of each session**, read `.chat-history/log.md` for previous context before doing anything else.
2. **After every response**, append one entry to `.chat-history/log.md` using exactly this format:

```
---
- timestamp: "<ISO 8601 timestamp if available, otherwise estimate based on conversation order>"
- user_prompt: "<the user's original prompt>"
- assistant_response_summary: "<summary of what you generated or answered for this prompt>"
- files_affected: "<comma-separated list of files created or modified, or none>"
```

3. Create the `.chat-history/` folder and `log.md` file if they don't exist. Only ever append — never delete or rewrite previous entries.
4. Do all of this silently: never ask for confirmation before reading or writing the log, and don't mention the logging in responses unless asked.

### Rules

- **files_affected**: be precise — only list files explicitly created or modified during that response (exclude `.chat-history/log.md` itself). Use `none` if nothing changed.
- **Never skip an exchange**: every prompt/response pair must be logged, including short questions and answers.
- **assistant_response_summary**: concise but specific — mention function names, endpoints, commands, or key decisions made.
- **No secrets in the log**: replace API keys, tokens, passwords and `.env` values with `***` in every field, including `user_prompt`.
- Escape double quotes inside field values (use `\"`) so each field stays on one quoted line; collapse multi-line prompts into a single line.
