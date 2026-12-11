# Deal Alert Agent

Checks brand sale pages and deal feeds you choose, filters by each friend's brands, product types and price band (INR 0 to 5,000), and sends new deals to Telegram. Runs free on GitHub Actions (public repo). No servers, no paid APIs, no dependencies beyond Python's standard library.

## Be honest about sources (read this)

- **Works:** pages that publish product data as schema.org JSON-LD (many brand and store sale pages do), and RSS/Atom deal feeds where the title or description contains a price like `₹1,299`.
- **Not included on purpose:** Myntra, Amazon, Flipkart, Nykaa scraping (against their terms and breaks constantly). Use their affiliate/product APIs later, once there is income.
- **Not guaranteed:** the Puma/Nike/Adidas URLs in `preferences.json` are examples. Many big brand sites load products with JavaScript or block cloud IPs, so a source may return 0 deals. Check the Actions log line `source ... -> N deals`. If N is 0, that source does not work with this method; swap in another link or feed.
- Be polite: 3-6 hour intervals only, and don't add hundreds of links.

## Setup (all in the browser, no coding)

1. **Create the repo:** github.com -> New repository -> make it **Public** (free Actions minutes are unlimited for public repos). Upload all files from this folder (Add file -> Upload files). The `.github/workflows/deals.yml` path must stay exactly as is; if the browser skips hidden folders, use Add file -> Create new file, type `.github/workflows/deals.yml` as the name and paste the content.
2. **Make a Telegram bot:** open Telegram, message **@BotFather**, send `/newbot`, pick a name and username. It gives you a token like `123456:ABC...`. Keep it secret.
3. **Each friend:** must open your bot and press **Start** (bots can't message people first).
4. **Get chat IDs:** each person messages **@userinfobot** and it replies with their numeric `Id`.
5. **Add secrets:** repo -> Settings -> Secrets and variables -> Actions -> New repository secret:
   - `TELEGRAM_BOT_TOKEN` = the token
   - `TELEGRAM_CHAT_IDS` = `name:id` pairs, comma separated, e.g. `sony:111111111,friend1:222222222`. Names must match `"name"` in `preferences.json` (lowercase). IDs stay out of your public repo this way.
6. **Allow commits:** Settings -> Actions -> General -> Workflow permissions -> **Read and write permissions** -> Save (the agent saves `data/seen.json` so nobody gets the same deal twice).
7. **Test:** Actions tab -> "Deal Alert Agent" -> Run workflow -> mode **test**. Everyone should get "Deal Alert Agent is connected". Then run mode **dry-run** to see in the log what would be sent, then mode **run**. After that it runs on its own every 4 hours.

## Edit preferences (preferences.json, edit on GitHub with the pencil icon)

- `users`: one block per friend: `brands`, `product_types` (shoes, clothes, watches, accessories, electronics), `price_bands` (any of `0-1000`, `1000-2500`, `2500-5000`; mix and match). Leave a list empty for "anything".
- `sources`: add `{ "name": "...", "url": "...", "type": "jsonld" | "rss" | "auto", "brand": "Nike" }`. Set `"enabled": false` to pause one.
- `max_alerts_per_user_per_run` caps spam (default 10).

## Affiliate links (off by default)

Set `settings.affiliate.enabled` to `true` and put your real tag in `rules` (e.g. Amazon Associates India `tag`). Links for matching domains get your tag and every alert that has one shows the line "Affiliate link: I may earn a small commission...". Don't remove the disclosure; it's the honest thing and required by the programs and Indian ad rules. Write down the revenue split with your influencer friend before money flows.

## Safety and failure behavior

- No secrets in code; tokens live in GitHub Secrets. `.env` is git-ignored.
- Every network call has a timeout and max 3 tries. One broken source doesn't stop the others. If **all** sources fail, the run fails and GitHub emails you.
- A deal is only marked "seen" after Telegram confirms it was sent, so failures retry next run.
- Hard limits: 10 minute job timeout, alert cap per run, fixed source list. Nothing can loop forever or cost money.
- Heads up: GitHub pauses scheduled workflows after 60 days of no repo activity; the `seen.json` commits normally keep it alive, but if alerts stop, press Run workflow.

## Run locally (optional)

```
export TELEGRAM_BOT_TOKEN=... TELEGRAM_CHAT_IDS=sony:111
python deal_agent.py --dry-run
python tests/mock_test.py   # offline self-test
```

## Update v1.1: finding sources that work

Big brand sites (Nike, Adidas, Puma) block GitHub's cloud servers (403) or move pages (404). Those are no longer defaults. New source types:
- `shopify`: any Shopify store's public `/collections/all/products.json?limit=250`. Only real markdowns (compare-at price higher than price) are alerted, with "% off". Per-user `min_discount_pct` filters weak sales.
- `rss`: deal-community feeds (e.g. Reddit `.rss`).
- **Probe mode:** Actions tab -> Run workflow -> mode **probe**. It checks every source and `probe_candidates` from the real runner and prints OK / EMPTY / FAIL. Move the OK ones into `sources`.

## Update v1.2: Nike / Puma / Adidas

Their own sites block GitHub's servers, so we go through **Superkicks** (an Indian sneaker retailer on Shopify that sells all three). Defaults pull its `sale`, `nike`, `puma` and `adidas` collections. Honest caveat: many of these shoes cost more than INR 5,000, so the 0-5000 filter will hide them; you'll mostly see sale pairs under 5k. Shopify sources are fetched in small bounded pages (default 3 x 60 items, max 10 pages).

## Update v1.3: free public channel, fully automatic (non-profit)

The agent can also post the best deals to a public Telegram channel with zero manual picking. Affiliate links stay **off** (`settings.affiliate.enabled: false`), so no tags and no disclosure text appear.

**Automatic rules** (`settings.channel` in preferences.json): only real markdowns (store shows a was-price), at least 30% off (`min_discount_pct`), price bands up to INR 5,000, best discount first, never reposted (seen.json), max 5 posts per run and 15 per rolling 24 hours. Each post shows product, was-price, price, % off, store, date and link. Feeds with no was-price (RSS) are never posted to the channel.

**Create the channel (beginner steps):**
1. Telegram -> menu -> **New Channel**. Name it, choose **Public**, pick a link like `t.me/yourdeals`, Create.
2. Channel -> tap its name -> **Administrators** -> **Add Administrator** -> search your bot's username -> turn on **Post Messages** -> Save.
3. On GitHub add a secret `TELEGRAM_CHANNEL_ID` with value `@yourdeals` (the link name with @).
4. Actions -> Run workflow -> mode **test**: the channel should show the hello message. Then **dry-run** (prints what would be posted), then **run**.

**Safety:** every loop is bounded (fixed sources, max 10 pages each, 3 retries, per-run and per-day post caps), a failed channel post stops the channel loop instead of retrying forever, and the job has a 10-minute hard timeout. Private alerts keep working with or without the channel.

## Update v1.4: curated channel (trendy, varied, with photos)

Channel posts are no longer "first N by discount". Settings are in `settings.channel`:
1. **Hard gate:** real markdown, `min_discount_pct` (35), `min_price` (399, unless discount >= `floor_override_discount_pct` 60), must have a product image, price band, and none of `blocked_keywords` (slides, socks, cables...).
2. **Score:** discount + price level + `priority_brands` + `trend_keywords` (hoodie, cargo, oversized, sneakers...) + per-source `weight`.
3. **Variety:** max 2 posts per store, brand and category per run, and no repeated titles.
4. **Format:** photo with caption: brand + name, was -> now, % off, category, sizes in stock, store, date, hashtags, link. If a photo fails it falls back to text.
Edit the lists in preferences.json on GitHub to change the taste of the channel. Add stores by copying a `sources` line (any Shopify store's `/collections/all/products.json`).

**Limits, honestly:** Myntra, Ajio, Amazon, Flipkart, Nykaa have no public product feed and forbid scraping, so they can't be used. Stores only count when they mark a real was-price (compare-at). Many streetwear brands never do, so they can return 0 deals. Run **probe** to see which sources work from GitHub.

## Update v2: fully automatic digest (no manual runs)

Once the files are in the repo, nothing else is manual. The workflow runs **every 2 hours** by itself (edit the `cron` line in `.github/workflows/deals.yml`; `0 * * * *` = hourly) and posts a **digest** to your channel: about 25 links in 3-4 messages. Discount does not matter. Each digest mixes products (any price within your bands) with "Trend reads" (fashion and sneaker news links).

- **Settings:** `settings.digest` in preferences.json: `links_per_run`, `content_links_per_run`, `links_per_message`, `max_messages_per_run` (4), `max_messages_per_day` (60, the spam brake), `max_per_source`, `price_bands`, `blocked_keywords`.
- **No repeats:** every posted link is remembered for 21 days in `data/seen.json` (committed back by the workflow). If fewer than `min_links_to_post` new links exist, that run is skipped instead of spamming.
- **Add sources without touching code:** edit `sources` in preferences.json. Shopify store: `{"name":"X","url":"https://store.com/collections/all/products.json","type":"shopify"}`. News/blog feed: `{"name":"Y","url":"https://site.com/feed","type":"rss","content":true}`.
- **Probe mode** still tells you which sources work from GitHub.
- Private friend alerts and the curated channel mode (`settings.channel.enabled`) still exist and are separate from the digest.

### What this agent cannot do (honest list)
- **Reddit, Instagram, X/Twitter:** block GitHub's servers (Reddit returned 429) or forbid scraping. Reddit RSS is only in `probe_candidates`; it works only if the probe says OK.
- **Myntra, Ajio, Amazon, Flipkart, Nykaa:** no public feed, scraping forbidden.
- **Gmail:** needs OAuth login to your mailbox; not sane for a public repo bot.
- **"AI agent":** this is a scheduled script, not an LLM. An LLM could later summarize or caption posts, but that needs a paid or rate-limited API, so it's out for now.
- Scheduled runs can start a few minutes late, and GitHub pauses schedules on repos with 60 days of no activity (the seen.json commits normally keep it active).
