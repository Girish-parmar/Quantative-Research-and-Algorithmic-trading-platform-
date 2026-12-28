# The cloud server

This puts the paper trading app on a server that you reach with your own web address and HTTPS.
It stays paper trading. Nothing on this page turns on real money.

**You need:** a Linux server (4 processors, 8 GB of memory and 80 GB of disk are a good start; this is my
estimate, not a measured limit), Docker with Compose, `gpg`, and a domain name that points to the server.

## 1. Close the server

1. Log in with an SSH key, and turn off SSH logins with a password.
2. Let only the ports 22, 80 and 443 in. Use the firewall of your provider: Docker goes around the one on the
   server itself.
3. Turn on automatic security updates.

The app itself opens only 80 and 443. The database and Redis are not reachable from outside.

## 2. Set the values

In the file `.env` on the server, next to the values that you already use at home, add:

| Name | Value |
|---|---|
| `SITE_ADDRESS` | your domain, such as `desk.example.com`, without `https://` |
| `REDIS_PASSWORD` | the output of `openssl rand -hex 32` |

Make every other password again for the server with the same command. If you bring your data from another
computer, `MASTER_KEY` must stay the old one. Otherwise make a new one with `openssl rand -base64 32`.

`chmod 600 .env`. Never paste these values into a chat, an email or a ticket.

Optional: `TIME_SERVER` (another clock to compare with; the usual one is `time.cloudflare.com`),
`RESEARCH_MEMORY` (the most memory that backtests may use; usually `4g`), `WEB_NETWORK` (another private
network, if `172.30.90.0/28` is already used).

## 3. Start

```
docker compose --env-file .env -f infra/docker-compose.yml -f infra/docker-compose.prod.yml up --build --detach --wait
docker compose --env-file .env -f infra/docker-compose.yml -f infra/docker-compose.prod.yml exec api \
  python -m quantdesk.apps.api create-owner YOUR_NAME
```

The web server gets its certificate by itself and renews it. For this, the ports 80 and 443 must be open and
the domain must already point to the server.

**Check:** `https://YOUR_DOMAIN` shows the login. `http://` moves to `https://` by itself. After two minutes, the
page System says that everything is fine.

## 4. Let somebody outside watch it

If the whole server stops, nothing on it can tell you. So use a monitor that runs somewhere else:

1. Let it open `https://YOUR_DOMAIN/api/v1/health/everything` every minute. The answer is `ok`, or an error when a
   program, a store, the disk, the clock or the backup has a problem. It never says which, because anybody can
   open it. The page System says it.
2. Let it write to your phone when the answer is not `ok` twice.

## 5. Save it every night

See [backup.md](backup.md). A server without a tested copy is not finished.

## New version

1. Save a copy: `infra/backup.sh save`.
2. Get the new version and run the command of step 3 again. The database is brought to the new version by itself.
3. Look at the page System. If something is wrong, go back: old version, then restore the copy.

Do this when the market is closed.

## Interactive Brokers

IB Gateway needs a login with its own window, and again every week. It runs beside the app, not inside of it. Give its
address in `IBKR_GATEWAY`. Alpaca needs nothing like this.
