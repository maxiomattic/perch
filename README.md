# perch

Follow X (Twitter) accounts without an X account. perch is a small self-hosted
server that checks the public, logged-out profile page of every account you
follow, saves their posts, and shows them in a simple Nitter-style timeline.
Every account also gets an RSS feed.

- No X account, API key, or login. It reads the same page anyone sees at `x.com/<name>`.
- One process, Python standard library only, SQLite storage.
- Web client: timeline, profiles, follow/unfollow, paste a whole list at once.
- Posts show full text (long posts too), photos, videos, quoted posts, replies and counts.
- RSS per account, one combined feed, and OPML export for feed readers.
- Polite by default: requests are spaced evenly under a per-minute cap, and it
  pauses on its own if X starts refusing requests.

![timeline](docs/timeline.png)

## Run it

You need Python 3.11 or newer.

```sh
git clone https://github.com/maxiomattic/perch
cd perch
python3 -m perch --bind 0.0.0.0 --port 8080
```

Open http://localhost:8080, go to **Following**, and add some handles. Posts
appear within a minute or two.

### Docker

```sh
docker compose up -d
```

Data lives in the `perch-data` volume. Edit `compose.yaml` to set a password.

### systemd

See [`contrib/perch.service`](contrib/perch.service).

### Cloudflare

To reach perch from anywhere without opening a port, put the Worker in
[`contrib/cloudflare`](contrib/cloudflare) in front of it. It connects through a
Cloudflare Tunnel with no public hostname (Workers VPC) and has its own sign-in
page, so leave `PERCH_PASSWORD` unset behind it.
The steps are at the top of `wrangler.example.jsonc`.

## Settings

Every option can be a flag or an environment variable.

| Flag | Environment | Default | Meaning |
|---|---|---|---|
| `--bind` | `PERCH_BIND` | `127.0.0.1` | Address to listen on |
| `--port` | `PERCH_PORT` | `8080` | Port |
| `--data` | `PERCH_DATA` | `./data` | Folder for `perch.db` |
| `--interval` | `PERCH_INTERVAL_MINUTES` | `15` | How often each account is checked |
| `--max-rpm` | `PERCH_MAX_RPM` | `30` | Most requests per minute to x.com |
| `--workers` | `PERCH_WORKERS` | `4` | Requests allowed at the same time |
| `--keep` | `PERCH_KEEP` | `200` | Posts kept per account |
| `--alert-cmd` | `PERCH_ALERT_CMD` | none | Command to run (message on stdin) if nothing has been read for 6 hours |
| | `PERCH_PASSWORD` | none | Require this password (see below) |

With `PERCH_PASSWORD` set, browsers get a sign-in page and stay signed in for
a year. Feed readers can't sign in, so the OPML export gives them feed links
that carry a key; the key opens feeds only. Changing the password signs
everyone out and changes the key.

With many accounts the rate cap sets the pace: 600 accounts at 30 requests a
minute are each checked every 20 minutes, whatever the interval says. The
Following page shows the real figure.

You can also manage accounts from the command line:

```sh
python3 -m perch add alice bob https://x.com/carol
python3 -m perch list
```

## Feeds

- `/rss/<handle>.xml`: one account
- `/rss/all.xml`: everyone, newest 200 posts
- `/perch.opml`: every account's feed, for importing into a reader

## Things to know

- **Only the newest few posts.** The logged-out profile page shows roughly the
  latest five posts. perch keeps everything it has seen, but an account that
  posts more than that between two checks will have gaps. Check busy accounts
  more often if that matters.
- **Protected accounts can't be read.** Their posts aren't on the logged-out page.
- **Rate limits.** X doesn't publish a limit for logged-out pages. In one test
  from a home connection, 200 requests in a minute and about 100 a minute for
  five minutes all went through. Limits can change at any time, and a burst of
  requests for accounts that don't exist was refused much sooner. If X refuses
  a request, perch stops all requests for an hour, doubling up to six hours.
- **It can break.** perch reads data embedded in x.com's page. If X changes the
  page, parsing may stop until perch is updated. The status dot in the top bar
  turns amber when nothing has been read for three hours.
- **Media loads from X.** Images and videos are loaded by your browser straight
  from X's servers.
- **Exposing it.** perch listens on localhost by default. If you put it on a
  network, set `PERCH_PASSWORD` or put it behind a VPN such as Tailscale.

Reading public pages this way may conflict with X's terms of service. Use it
for personal reading at a modest rate.

## Development

```sh
python3 -m unittest discover -s tests
```

## License

MIT
