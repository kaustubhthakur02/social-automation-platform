# Social automation platform

FastAPI + SQLAlchemy 2 + Alembic + Postgres 17. Python 3.12, managed with uv.

## Commands (run from this folder)

- `docker compose up -d`: start Postgres
- `uv run alembic upgrade head`: apply migrations
- `uv run alembic revision --autogenerate -m "message"`: new migration after changing `models.py`; read it before applying. Autogenerate misses changes to CHECK constraints, including new enum values: write those by hand
- `uv run fastapi dev src/app/main.py`: run the app, docs at http://127.0.0.1:8000/docs
- `uv run python -m app.auth`: set or change the admin password, then restart the app
- `uv run python scripts/sample_post.py`: add a made-up post and print its approve link
- `uv run python scripts/run_evals.py`: score the AI writing on the sample topics. Real OpenAI calls, a few rupees. Run it after every change to a prompt, pack, check or model
- `uv run pytest` and `uv run ruff check`: run both before every commit

## Structure

- `src/app/config.py` settings, `database.py` session, `models.py` tables, `schemas.py` API input and output
- `src/app/auth.py` admin login; every path needs it unless listed in `PUBLIC_PATHS`
- `src/app/businesses.py` business and brand profile routes
- `src/app/approvals.py` asks for approval and serves the approve page (`templates/approve.html`)
- `src/app/posts.py` admin pages to plan posts (list, add, edit) and the post page: write with AI, add images, ask for approval, take back
- `src/app/drafts.py` writes a post's text and saves it, with every step (`RunStep`) and cost (`UsageRecord`)
- `src/app/writer.py` the LangGraph graph: build prompt, write, check, retry at most 2 times. No database
- `src/app/ai.py` the only file that calls OpenAI, and the model prices; `checker.py` the checks and limits
- `src/app/prompts/` prompt layers, with one task template per post type; `src/app/packs/<industry>/` rules and banned claims per industry; `evals/` sample topics
- `src/app/content.py` saves captions and uploaded images of the version not yet sent for approval; `images.py` checks, converts, stores and serves images (`media/`, a Docker volume on the server)
- `src/app/publisher.py` Instagram and Facebook, `whatsapp.py` sending, `webhook.py` receiving
- `migrations/` Alembic; `tests/` use a separate `<POSTGRES_DB>_test` database
- `Dockerfile`, `docker-compose.prod.yml`, `DEPLOY.md` the server, https://social.kriyolabs.com

## Rules

- This repo is public. Never commit `.env`, tokens, client photos, client brand data or phone numbers.
- Never publish a post without approval. Publishing must check that the latest `Approval` is approved.
- Never change a `GeneratedAsset` version after asking for approval: make a new version.
- An approve link lets anyone who has it decide: never log or share one.
- The AI may use only facts from the brand profile and the post. Fix a bad post by adding a rule, a check or an eval topic, not only by editing that post.
- Slide text is a `slide_text` asset: headline, line break, body. A written post stays `planned` until its slides exist; only then is it `prepared`.
- Settings in the shell win over `.env`, such as an exported `OPENAI_API_KEY`.
- Keep code the same for every business: differences belong in the brand profile or the industry pack.
- Add a path to `PUBLIC_PATHS` only if it does its own check (a token or a signature).
- Posting times are "HH:MM" in the business's own timezone.
