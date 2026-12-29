# Hosting on the server

Address: https://social.kriyolabs.com. Folder on the server: `/opt/social-automation`.
The shared Caddy (`/opt/server-infra`) handles https and forwards to the `social-api` container.

The server also runs another live app. Run the commands below only inside `/opt/social-automation`,
and never run `docker compose down -v`: `-v` deletes the database and the uploaded images.

## First time

```bash
git clone https://github.com/kaustubhthakur02/social-automation-platform.git /opt/social-automation
cd /opt/social-automation
cp .env.production.example .env
chmod 600 .env
nano .env                       # fill in the values
docker compose build
```

Set the admin password (it asks twice and writes the hash to `.env`):

```bash
docker compose run --rm --no-deps --user root -v "$PWD:/work" -w /work api python -m app.auth
```

Start it, and check that `db`, `redis` and `api` become `healthy` and `worker` is `Up`:

```bash
docker compose up -d
docker compose ps
```

Then add this to `/opt/server-infra/Caddyfile`:

```
social.kriyolabs.com {
    reverse_proxy social-api:8000
}
```

Check the file, and reload only if it is valid:

```bash
cd /opt/server-infra
docker compose exec caddy caddy validate --config /etc/caddy/Caddyfile
docker compose exec caddy caddy reload --config /etc/caddy/Caddyfile
```

Edit the Caddyfile on the server with `nano`. Tools that replace the file (rsync, `sed -i`) leave the
running container with the old copy until `docker compose restart caddy`.

## Updating

Push from the laptop, then on the server (migrations run by themselves):

```bash
cd /opt/social-automation
git pull
docker compose up -d --build
```

The first build with Reels downloads FFmpeg, about 500 MB: check with `df -h /` that there is room.

After changing `.env`, run `docker compose up -d` again. `restart` does not read it.

## Google Drive

One Drive folder for all clients, with a folder per client and, inside each, a folder per topic.

Once, on https://console.cloud.google.com:

1. Make a project, for example `kriyolabs-social`.
2. APIs & Services > Library > Google Drive API > Enable.
3. IAM & Admin > Service Accounts > Create. Name it `social-photos` and skip the roles.
4. Open it > Keys > Add key > Create new key > JSON. A file downloads. It is a secret: never commit or send it.

In Drive, share the folder that holds all the client folders with the service account's email address, as Viewer.

On the laptop, in the platform folder, save the key in `.env`, then restart the app:

```bash
uv run python -m app.drive ~/Downloads/the-key-file.json
```

For the server, copy that one line from the laptop's `.env` (`GOOGLE_KEY=...`) into the server's `.env`
with `nano`, and run `docker compose up -d`. Then delete the downloaded file.

Last, open Clients > Photo folder and paste the link of each client's folder.

## Publishing

Approved posts are published every 5 minutes, when their posting time comes. Clients go through Buffer
until Meta has approved our app.

1. In Buffer, connect the client's Instagram and Facebook Page. Instagram must be a professional account
   (Business or Creator): Buffer can't publish to personal ones by itself.
2. On https://publish.buffer.com/settings/api, create an API key with these permissions: read and write
   posts, read the account, read insights, and read and write assets.
3. Put it in the server's `.env` as `BUFFER_API_KEY=...` and run `docker compose up -d`.
4. Open Clients > Connect Instagram and Facebook, and choose the accounts. Look at the approved posts listed
   there first: any that are already scheduled in Buffer by hand would be posted twice.

When something can't be published, the post is in "Needs you" on the Posts page. "Not sure if it is online"
means the connection broke at the last moment: look at the account before you publish it again.

## Numbers and client logins

The worker fetches the numbers of each post once a day, for 30 days after it is published. Buffer needs a
day before it has any. What can't be fetched is explained on the post page, under "Numbers", where you can
type it instead. Posts published by hand always need typing.

Our Meta app gives reach only after App Review approves `instagram_manage_insights`, `read_insights` and
`pages_read_user_content`. They were not in the first request.

Clients > Make a client login gives the client a name and a password for their own calendar and results. The
password is shown once; make a new one if it is lost.

## Everyday

```bash
docker compose ps                                     # is it running
docker compose logs -f api                            # app logs, Ctrl+C to stop viewing
docker compose logs -f worker                         # background jobs: photos, writing, slides, Reels, publishing
docker compose stop worker                            # pause them; "docker compose up -d" starts them again
docker compose exec api python scripts/sample_post.py # made-up post, prints an approve link
```

## Backups

Daily at 02:30, kept for 14 days. Add with `crontab -e`:

```
30 2 * * * cd /opt/social-automation && docker compose exec -T db sh -c 'pg_dump -U "$POSTGRES_USER" "$POSTGRES_DB"' | gzip > /root/social-$(date +\%F).sql.gz; find /root -maxdepth 1 -name 'social-*.sql.gz' -mtime +14 -delete
```

And the uploaded images, daily at 02:40:

```
40 2 * * * cd /opt/social-automation && docker compose exec -T api tar cz -C /app media > /root/social-media-$(date +\%F).tar.gz; find /root -maxdepth 1 -name 'social-media-*.tar.gz' -mtime +14 -delete
```

Run the first part of each once by hand and check that the files aren't empty. Copy backups off the server now and then.
