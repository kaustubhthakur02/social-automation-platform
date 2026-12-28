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

Start it, and check that both services become `healthy`:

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

After changing `.env`, run `docker compose up -d` again. `restart` does not read it.

## Everyday

```bash
docker compose ps                                     # is it running
docker compose logs -f api                            # app logs, Ctrl+C to stop viewing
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
