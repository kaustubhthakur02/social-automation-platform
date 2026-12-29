# Social automation platform

FastAPI + SQLAlchemy 2 + Alembic + Postgres 17. Python 3.12, managed with uv. Reels need FFmpeg (`brew install ffmpeg`; the Docker image has it).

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
- `src/app/auth.py` login of the admin and of clients; every path needs the admin unless listed in `PUBLIC_PATHS` or under `/my`
- `src/app/businesses.py` the API for businesses and brand profiles; `clients.py` the pages to add a client and change their details, and what is still to set up; `home.py` the first page after login
- `src/app/approvals.py` asks for approval and serves the approve page (`templates/approve.html`)
- `src/app/feedback.py` reads a client's comment with the AI: what to change in this post (`Approval.changes`) and lessons for the next ones (`FeedbackRule`)
- `src/app/lessons.py` a client's memory for the AI (lessons, word limits, first-try approvals as examples) and the page to change the lessons
- `src/app/posts.py` admin pages to plan posts (list, add, edit) and the post page: write with AI, make slides or a Reel, add images, ask for approval, take back
- `src/app/drafts.py` writes a post's text and saves it, with every step (`RunStep`) and cost (`UsageRecord`)
- `src/app/writer.py` the LangGraph graph: build prompt, write, check, retry at most 2 times. No database
- `src/app/ai.py` the only file that calls OpenAI, and the model prices; `checker.py` the checks and limits
- `src/app/prompts/` prompt layers, with one task template per post type; `src/app/packs/<industry>/` rules, banned claims and topic ideas per industry; `evals/` sample topics
- `src/app/content.py` saves the version not yet sent for approval: captions, slides, uploaded images; `images.py` checks, converts, stores and serves images (`media/`, a Docker volume on the server)
- `src/app/slides.py` draws the slides with Pillow (1080 x 1350 JPEG, Poppins from `fonts/`). No AI and no database
- `src/app/reels.py` makes the Reels (1080 x 1920 MP4): Pillow draws every frame, FFmpeg adds the music and encodes. Also converts uploaded music. No AI and no database
- `src/app/looks.py` admin pages for each client's logo, colours and Reel music, with a sample slide
- `src/app/drive.py` the only file that calls Google Drive (read only, service account); `photos.py` copies a post's photos into `MediaAsset` and has the page for each client's Drive folder
- `src/app/jobs.py` what the background jobs do: sync photos, make due posts, read answers, remake after a "no", skip unanswered posts, check approved posts; `publishing.py` publishes them; `worker.py` when they run (Celery and Beat)
- `src/app/publishing.py` publishes due posts (`Publication`, one per post and platform), retries, and the buttons on the post page; `accounts.py` the page that connects a client's accounts (`SocialAccount`)
- `src/app/publisher.py` the only file that publishes through our Meta app, and the three errors; `buffer.py` the only file that calls Buffer
- `src/app/tracking.py` saves the numbers of published posts (`Metric`), fetched daily or typed on the post page; `insights.py` the only file that reads them from Meta (Buffer's come from `buffer.py`)
- `src/app/results.py` counts them: by topic, type and time, ideas for next posts, first-try approvals. `dashboard.py` shows them and the calendar, to you and, under `/my`, to a client
- `src/app/logins.py` each client's login (`Business.login_name`), and `logged_in_client`, the check behind every `/my` page
- `src/app/templates/` the pages: `admin.html` is the frame, `client.html` the same for clients, `ui.html` the shared pieces (icons, status labels, avatars, carousel). `src/app/static/` the one stylesheet and script, and the fonts; `templating.py` gives their addresses
- `src/app/whatsapp.py` sending, `webhook.py` receiving
- `migrations/` Alembic; `tests/` use a separate `<POSTGRES_DB>_test` database
- `Dockerfile`, `docker-compose.prod.yml`, `DEPLOY.md` the server, https://social.kriyolabs.com

## Rules

- The AI never draws text or logos: `slides.py` does.
- A slide with `drawn` set shows its version's `slide_text`. When the text changes, it must be drawn again or removed.
- A Reel uses the same assets as a carousel: `slide_text` is the text of a scene and `photo` its photo. Only the finished file differs: one `reel` instead of `slide`s (`file_kind`).
- A Reel is five scenes of 4 to 8 seconds, so 20 to 40 seconds. Keep text and logo inside the limits in `reels.py`: Instagram covers the rest with its buttons. The first frame is the cover, so its text is there at once.
- One video at a time (`one_at_a_time`), and never all frames in memory: the server is small.
- Facebook processes a Reel after we publish it, so it is `processing` until `follow_up` sees it online, as with Buffer.
- One KriyoLabs Drive, a folder per client, a folder per topic inside it. Look for a topic folder only inside its client's folder, and remove a post's `MediaAsset` rows when its client or folder changes: photos of clients must never mix.
- `MediaAsset` is what Drive has now; the `photo` assets are what the slides were made with. Getting photos never changes slides already made, or the post's status.
- Slides and Reels are made at full size at once (it is free), so there is no separate low-quality preview.
- A post is made automatically from the Thursday before its week (6:00, client's time), or within the hour if urgent or added late. `prepare_due` makes only first versions; `follow_answers` makes the remakes.
- A job never overwrites text, captions or slides that exist. It never retries a `prepare_failed` post, because each try costs money. A post that has to wait (photos, AI limit) stays `planned`, with the reason in `error`.
- After a "no", only what the client complained about changes: `kept_texts` copies the rest from the version they saw. The remake ends as `prepared`, so a person checks it and sends it.
- A comment is read once (`Approval.changes` is set, even if the AI's answer was useless), so it is never paid for twice. `Post.status` and the saved versions are the only state: there is no LangGraph checkpointer, and a restart continues from them.
- When the topic, type or notes change after a "no", `start_over` is set and nothing of the old version is reused.
- Lessons belong to one client and never go to another. Word limits from lessons can only tighten `LIMITS`. Photo and design lessons are for people, not in the prompt.
- Reminders are sent by a person through a wa.me link until the Meta app is Live. An unanswered post is skipped at its posting time.
- `ready` means approved, and checked by `finalize_approved`. Publishing takes only `ready` posts.
- Never post twice. `Publication` is saved as `sending` before the call. Raise `TryAgain` only when the post is surely not online, `Unsure` when it may be: only a person may repeat that one.
- Only the worker publishes. Buttons change the `Publication` and the worker does the rest. The page at `/publish` is the exception: it publishes at once, for Meta's App Review.
- A post more than 2 hours late waits for a person. Accounts connected after the posting time are not used for that post: it may have been posted by hand.
- A social account belongs to one client. Tokens stay in `.env`, and go in request headers, never in addresses (those are logged).
- Run one worker, with `--pool solo`: two would do the jobs twice.
- A client who is logged in gets only `/my` pages. Those take the business only from `Client` (the session), never from the address, and never show `Post.error`, notes or costs. A picture there is `seen_image`: the version we asked them about, never a newer draft.
- A number we don't know is empty, never 0. A fetched number wins over a typed one. `Metric` belongs to the post, because a post published by hand has no `Publication`.
- Meta gives each group of numbers by its own permission, so ask for them separately and save what we get. Buffer says 0 for "unknown" too.
- Pages use the classes and colour variables of `static/app.css` (ink and white, violet only for what is active or measured), never their own colours: each one has a light and a dark value. The dark list is there twice, so change both.
- `static/robot.js` is the robot of kriyolabs.com, dot for dot. Change it only together with the website. `<canvas data-robot="calendar">` starts as that shape; on Home (`data-guide`) it turns into the `data-shape` of the part under the mouse.
- The stages of a post, on Home and in the filter of the post list, are `STAGES` in `posts.py`. A new `PostStatus` belongs in one of them, except skipped.
- Every page works without JavaScript; `app.js` only adds extras. `/static/` is public, so nothing private goes there.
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
