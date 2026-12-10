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
