# 施永青「C觀點」文章庫

A local website for browsing the am730 column archive: FastAPI + SQLite
backend, React frontend.

## Features

- **Browse by date** — articles grouped by year (most recent expanded by
  default), newest first.
- **Browse by tag** — every hashtag the archive has, sorted by frequency,
  with a live search-as-you-type filter over the tag list.
- **Filter tags by year** — pick a year (or 全部年份 for all) on the tag
  page to see only that year's tags and counts. The selected year carries
  through when you click a tag, into the article list, and back again —
  it doesn't reset partway through.
- **Article view** — full text, source link, and clickable tags; article
  body text is rendered 20% larger than the rest of the UI for readability.
  The "back" link remembers where you came from (the date list, or a
  specific — optionally year-scoped — tag).
- **Dark mode** — a header toggle switches themes and remembers your
  choice (`localStorage`); on a first visit with no saved preference it
  follows the OS/browser's `prefers-color-scheme`.
- **Incremental daily updates** — `sync_articles.py` fetches only articles
  published since the last sync (stops at the first one it already has),
  so keeping the archive current never means re-fetching everything.
- **Cantonese podcast** — a public RSS feed of new columns read aloud in
  Cantonese (`/podcast.xml`), importable in Apple Podcasts. Historical
  articles are not backfilled; each newly synced article becomes one
  episode. If the primary Hong Kong voice fails, synthesis falls back to
  the other Cantonese neural voices so a new column can still be published.
- **One-command Docker deployment** — see below; the container runs the
  same incremental sync in the background on startup.

## Run with Docker

The simplest way to run it — no local Python/Node setup needed:

```bash
docker build -t cpoint .
docker run -p 8420:8420 cpoint
```

Open <http://localhost:8420/>. `articles.db` is checked into the repo and
baked into the image, so it works immediately; on startup the container
also runs `sync_articles.py` in the background to pull in anything
published since the image was built (see "Keeping it up to date" below —
same script, same stop-at-known-article behavior).

## First-time setup (without Docker)

From the repository root:

```bash
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt

cd frontend
npm install
npm run build
cd ..
```

`articles.db` is checked into the repo, so no migration step is needed —
a fresh clone already has the full archive. `migrate_to_sqlite.py` only
matters if you're re-bootstrapping from a raw local scrape
(`articles_<year>/*.txt`) instead of using the checked-in database; if you
ever need to start from a completely empty database instead, run
`python3 sync_articles.py` — it walks the entire listing API from empty
and populates `articles.db` directly (slower, since it fetches every
article body over the network, but self-contained).

## Run it

```bash
source venv/bin/activate   # if not already active
python3 server.py
```

Open <http://localhost:8420/>.

## Keeping it up to date

New articles are published roughly daily (weekdays). You can always pull
in whatever's new by hand — it stops as soon as it reaches an article
already stored, so it never re-walks the full archive:

```bash
python3 sync_articles.py
```

`server.py` reads `articles.db` live, so a sync takes effect immediately —
no restart needed.

**Automated daily sync.** [`.github/workflows/sync-articles.yml`](.github/workflows/sync-articles.yml)
runs the same script on a schedule (06:00 HKT daily, plus a manual
`workflow_dispatch` trigger), and commits + pushes `articles.db` to `main`
as soon as it finds new articles, then again if podcast publish adds
episode rows. A later TTS failure does not roll back the article commit,
and episodes that already synthesized are still committed. The
deployed instance is on Dokploy with GitOps enabled watching `main`, so a
push from this workflow automatically triggers a rebuild + redeploy there
— the full loop (scrape → commit → redeploy) runs unattended every
morning with no manual step.

## Podcast (Apple Podcasts)

Feed URL: <https://cpoint.paklau.com/podcast.xml>

In Apple Podcasts: Library → Follow a Show by URL, paste that link.
Cover art is served at `/podcast-cover.jpg`. Cantonese only; episodes
start from 2026-11-09 and only accrue when `sync_articles.py` picks up a
new column.

Audio files are stored on Cloudflare R2 (audio-only AAC M4A). The daily
article-sync workflow publishes them. Set these GitHub Actions secrets
before the first episode will appear:

- `R2_ACCOUNT_ID`
- `R2_ACCESS_KEY_ID`
- `R2_SECRET_ACCESS_KEY`
- `R2_BUCKET`
- `PODCAST_MEDIA_BASE_URL` — public origin for objects, e.g.
  `https://audio.cpoint.paklau.com` (R2 custom domain on the bucket).
  Object keys are `yue/{nid}.m4a`.

The feed owner email defaults to `radishlau@gmail.com` (`PODCAST_OWNER_EMAIL`
overrides it). Optional: `SITE_URL` (defaults to `https://cpoint.paklau.com`).

If Cloudflare Bot Fight Mode is on for `cpoint.paklau.com`, allow
Apple's crawler (`iTunes`, `AppleCoreMedia`) or the `/podcast.xml` and
`/podcast-cover.jpg` paths — the same class of 403 that previously hit
`Python-urllib` on the vocab sync.

## Development mode

For frontend changes with hot-reload, run two processes instead of the
built version above:

```bash
# terminal 1
source venv/bin/activate
uvicorn server:app --reload --port 8420

# terminal 2
cd frontend
npm run dev
```

Open <http://localhost:5173/> — Vite proxies `/api/*`, `/podcast.xml`,
and `/podcast-cover.jpg` to the backend on port 8420. Re-run `npm run build` (Step 2 above) when you're
done, so `python3 server.py` alone serves the latest frontend again.
