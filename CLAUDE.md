# Social automation platform

FastAPI + SQLAlchemy 2 + Alembic + Postgres 17. Python 3.12, managed with uv.

## Commands (run from this folder)

- `docker compose up -d`: start Postgres and Redis
- `uv run alembic upgrade head`: apply migrations
- `uv run alembic revision --autogenerate -m "message"`: new migration after changing `models.py`; read it before applying. Autogenerate misses changes to CHECK constraints, including new enum values: write those by hand
- `uv run fastapi dev src/app/main.py`: run the app, docs at http://127.0.0.1:8000/docs
- `uv run celery -A app.worker worker --beat --pool solo --loglevel INFO --schedule /tmp/social-beat`: the background worker, in a second terminal. It makes the posts that are due in your database, with real OpenAI calls, and really publishes approved posts of clients whose accounts are connected. Restart it after changing code
- `uv run python -m app.auth`: set or change the admin password, then restart the app
- `uv run python -m app.drive key.json`: save the Google service account key in `.env`, then restart the app
- `uv run python scripts/sample_post.py`: add a made-up post and print its approve link
- `uv run python scripts/run_evals.py`: score the AI writing on the sample topics. Real OpenAI calls, a few rupees. Run it after every change to a prompt, pack, check or model. `--set memory` scores lessons, examples and remakes; `--set software` the other industry
- `uv run python scripts/run_feedback_evals.py`: score how the AI understands clients' comments. Run it after changing `prompts/feedback.txt` or the model
- To run test files at the same time, give each run its own database: `TEST_DB=2 uv run pytest tests/test_jobs.py`
- `uv run pytest` and `uv run ruff check`: run both before every commit

## Structure

- `src/app/config.py` settings, `database.py` session, `models.py` tables, `schemas.py` API input and output
- `src/app/auth.py` admin login; every path needs it unless listed in `PUBLIC_PATHS`
- `src/app/businesses.py` business and brand profile routes
- `src/app/approvals.py` asks for approval and serves the approve page (`templates/approve.html`)
- `src/app/feedback.py` reads a client's comment with the AI: what to change in this post (`Approval.changes`) and lessons for the next ones (`FeedbackRule`)
- `src/app/lessons.py` a client's memory for the AI (lessons, word limits, first-try approvals as examples) and the page to change the lessons
- `src/app/posts.py` admin pages to plan posts (list, add, edit) and the post page: write with AI, make slides, add images, ask for approval, take back
- `src/app/drafts.py` writes a post's text and saves it, with every step (`RunStep`) and cost (`UsageRecord`)
- `src/app/writer.py` the LangGraph graph: build prompt, write, check, retry at most 2 times. No database
- `src/app/ai.py` the only file that calls OpenAI, and the model prices; `checker.py` the checks and limits
- `src/app/prompts/` prompt layers, with one task template per post type; `src/app/packs/<industry>/` rules and banned claims per industry; `evals/` sample topics
- `src/app/content.py` saves the version not yet sent for approval: captions, slides, uploaded images; `images.py` checks, converts, stores and serves images (`media/`, a Docker volume on the server)
- `src/app/slides.py` draws the slides with Pillow (1080 x 1350 JPEG, Poppins from `fonts/`). No AI and no database
- `src/app/looks.py` admin pages for each client's logo and colours, with a sample slide
- `src/app/drive.py` the only file that calls Google Drive (read only, service account); `photos.py` copies a post's photos into `MediaAsset` and has the page for each client's Drive folder
- `src/app/jobs.py` what the background jobs do: sync photos, make due posts, read answers, remake after a "no", skip unanswered posts, check approved posts; `publishing.py` publishes them; `worker.py` when they run (Celery and Beat)
- `src/app/publishing.py` publishes due posts (`Publication`, one per post and platform), retries, and the buttons on the post page; `accounts.py` the page that connects a client's accounts (`SocialAccount`)
- `src/app/publisher.py` the only file that publishes through our Meta app, and the three errors; `buffer.py` the only file that calls Buffer
- `src/app/whatsapp.py` sending, `webhook.py` receiving
- `migrations/` Alembic; `tests/` use a separate `<POSTGRES_DB>_test` database
- `Dockerfile`, `docker-compose.prod.yml`, `DEPLOY.md` the server, https://social.kriyolabs.com

## Rules

- The AI never draws text or logos: `slides.py` does.
- A slide with `drawn` set shows its version's `slide_text`. When the text changes, it must be drawn again or removed.
- One KriyoLabs Drive, a folder per client, a folder per topic inside it. Look for a topic folder only inside its client's folder, and remove a post's `MediaAsset` rows when its client or folder changes: photos of clients must never mix.
- `MediaAsset` is what Drive has now; the `photo` assets are what the slides were made with. Getting photos never changes slides already made, or the post's status.
- Slides are drawn at full size at once (drawing is free), so there is no separate low-quality preview.
- A post is made automatically from the Thursday before its week (6:00, client's time), or within the hour if urgent or added late. `prepare_due` makes only first versions; `follow_answers` makes the remakes.
- A job never overwrites text, captions or slides that exist. It never retries a `prepare_failed` post, because each try costs money. A post that has to wait (photos, AI limit) stays `planned`, with the reason in `error`.
- After a "no", only what the client complained about changes: `kept_texts` copies the rest from the version they saw. The remake ends as `prepared`, so a person checks it and sends it.
- A comment is read once (`Approval.changes` is set, even if the AI's answer was useless), so it is never paid for twice. `Post.status` and the saved versions are the only state: there is no LangGraph checkpointer, and a restart continues from them.
- When the topic, type or notes change after a "no", `start_over` is set and nothing of the old version is reused.
- Lessons belong to one client and never go to another. Word limits from lessons can only tighten `LIMITS`. Photo and design lessons are for people, not in the prompt.
- Reminders are sent by a person through a wa.me link until the Meta app is Live. An unanswered post is skipped at its posting time.
- `ready` means approved, and checked by `finalize_approved`. Publishing takes only `ready` posts.
- Never post twice. `Publication` is saved as `sending` before the call. Raise `TryAgain` only when the post is surely not online, `Unsure` when it may be: only a person may repeat that one.
- Only the worker publishes. Buttons change the `Publication` and the worker does the rest. The page at `/` is the exception: it publishes at once, for Meta's App Review.
- A post more than 2 hours late waits for a person. Accounts connected after the posting time are not used for that post: it may have been posted by hand.
- A social account belongs to one client. Tokens stay in `.env`, and go in request headers, never in addresses (those are logged).
- Run one worker, with `--pool solo`: two would do the jobs twice.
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
