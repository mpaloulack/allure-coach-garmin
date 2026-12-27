# Hosted Garmin connector

MCP server that lets people without a PC use Claude with their own Garmin data. It wraps
[garmin-personal-mcp](https://github.com/Mason-Levyy/garmin-personal-mcp) (Garmin's official
Personal API, read-only) and adds sign-in through your OIDC provider and one encrypted
Garmin key per user.

## Deploy

1. Copy `deploy/compose.example.yaml` and `deploy/.env.example` (as `.env`), and fill them in.
2. Make the `data` folder writable by uid 1001 only: `chown 1001:1001 data && chmod 700 data`.
3. `docker compose up -d`, then put your reverse proxy in front of port 8080.
4. Each user signs in on `/my/key` and pastes their Garmin key, then adds `https://<host>/mcp` in Claude.

Back up `data` and `MASTER_KEY` separately: without the master key, stored Garmin keys are unreadable.

## Update a dependency

Edit `requirements.in`, then:

```bash
uv pip compile requirements.in --generate-hashes --python-version 3.12 -o requirements.txt
python -m pytest tests
```

The server replaces internals of `garmin-personal-mcp`; `tests/test_server.py` checks they still fit.

## Release

`main` takes a pull request with green CI (squash merge). Every push to `main` publishes `:edge`.
A tag publishes `:X.Y.Z`, `:X.Y` and `:latest`:

```bash
git tag connector-v2.1.0 && git push origin connector-v2.1.0
```
