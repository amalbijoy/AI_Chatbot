# Security

## Credentials

Never commit API keys, database credentials, tokens, private keys, production environment files, or other secrets.

Create local configuration from [backend/.env.example](backend/.env.example) into an untracked `backend/.env` file, or pass credentials via local environment variables (`ANTHROPIC_API_KEY`, `OPENAI_API_KEY`, `EMERGENT_LLM_KEY`, `MONGO_URL`).

## Historical credential exposure and rotation

An API credential previously appeared in an earlier commit in this repository's Git history. Even though the file is no longer present in the current tree, Git history still retains prior commits until rewritten.

Required remediation:

1. **Revoke and rotate immediately**: Treat the previously exposed provider key as permanently compromised and revoke/rotate it in the provider dashboard.
2. **Optional Git history scrub**: If this repository is shared or pushed to a remote, scrub the historical secret from commit history (for example using `git filter-repo` or the hosting platform's secret-removal guide), force-push rewritten refs, and ask collaborators to re-clone.

CI also runs a static pattern check on every push and pull request to catch common provider key prefixes before they are committed.

## Runtime hardening

- Set explicit `CORS_ORIGINS` (using `*` automatically disables `allow_credentials`).
- Keep `GET /api/health` limited to non-sensitive metadata (`status`, `provider`, `model`); never expose API keys, `OPENAI_BASE_URL`, or MongoDB connection strings.
- Add authentication and per-user session ownership before exposing the API beyond localhost.
- Add request and rate limits.
- Restrict MongoDB network access and credentials.
- Keep detailed provider or database exceptions in server logs rather than API responses.
