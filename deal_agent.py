#!/usr/bin/env python3
"""Deal Alert Agent v1 - zero-cost, stdlib only (Python 3.9+).

Flow: fetch sources -> extract deals -> filter per friend -> skip already-sent -> Telegram.
Every loop is bounded (fixed source list, max retries, max alerts per run).

Usage:
  python deal_agent.py              # normal run
  python deal_agent.py --dry-run    # print alerts, send nothing, remember nothing
  python deal_agent.py --test       # send a hello message to every chat id
Env: TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_IDS ("name:123456,name2:789012")
"""
import argparse, html, json, logging, os, re, sys, time
import urllib.error, urllib.parse, urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent
PREFS_PATH = Path(os.environ.get("PREFS_PATH", ROOT / "preferences.json"))
SEEN_PATH = Path(os.environ.get("SEEN_PATH", ROOT / "data" / "seen.json"))
TELEGRAM_API = os.environ.get("TELEGRAM_API", "https://api.telegram.org")
UA = "Mozilla/5.0 (compatible; DealAlertAgent/1.0; personal use, low frequency)"
MAX_BYTES = 6_000_000  # per page; Shopify is fetched in small pages so this is plenty
RETRIES = 3
log = logging.getLogger("deal-agent")


# ---------- helpers ----------
def http_get(url, timeout=20):
    """GET with bounded retries + backoff. Returns text or raises last error."""
    last = None
    for attempt in range(1, RETRIES + 1):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept-Language": "en-IN,en;q=0.9",
                                                       "Accept": "application/json,application/xml,text/html;q=0.9,*/*;q=0.5"})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                data = r.read(MAX_BYTES + 1)
                if len(data) > MAX_BYTES:
                    raise ValueError("response too large")
                return data.decode(r.headers.get_content_charset() or "utf-8", errors="replace")
        except Exception as e:  # noqa
            last = e
            log.warning("GET %s failed (attempt %d/%d): %s", url, attempt, RETRIES, e)
            if isinstance(e, urllib.error.HTTPError) and e.code in (400, 401, 403, 404, 410):
                break  # blocked or wrong URL: retrying won't help
            if attempt < RETRIES:
                time.sleep(2 ** attempt)
    raise last


def parse_price(v):
    if v is None:
        return None
    if isinstance(v, (int, float)):
        return float(v)
    m = re.search(r"\d[\d,]*\.?\d*", str(v))
    return float(m.group(0).replace(",", "")) if m else None


# ---------- extractors ----------
def _walk(node):
    if isinstance(node, dict):
        yield node
        for v in node.values():
            yield from _walk(v)
    elif isinstance(node, list):
        for v in node:
            yield from _walk(v)


def extract_jsonld(page, base_url):
    deals = []
    for blob in re.findall(r'<script[^>]+application/ld\+json[^>]*>(.*?)</script>', page, re.S | re.I):
        try:
            data = json.loads(html.unescape(blob.strip()) if "&quot;" in blob else blob.strip())
        except ValueError:
            continue
        for n in _walk(data):
            t = n.get("@type")
            types = t if isinstance(t, list) else [t]
            if "Product" not in types:
                continue
            offers = n.get("offers")
            offers = offers if isinstance(offers, list) else [offers] if offers else []
            price, cur, url = None, None, n.get("url")
            for o in offers:
                if not isinstance(o, dict):
                    continue
                p = parse_price(o.get("price") or o.get("lowPrice"))
                if p is not None and (price is None or p < price):
                    price, cur, url = p, o.get("priceCurrency"), o.get("url") or url
            brand = n.get("brand")
            brand = brand.get("name") if isinstance(brand, dict) else brand
            if not n.get("name") or price is None or not url:
                continue
            if cur and str(cur).upper() != "INR":
                continue
            deals.append({"title": str(n["name"]).strip(), "price": price, "brand": brand,
                          "url": urllib.parse.urljoin(base_url, url)})
    return deals


PRICE_RE = re.compile(r"(?:₹|Rs\.?|INR)\s*([\d,]+(?:\.\d+)?)", re.I)


def extract_rss(page, base_url):
    deals = []
    try:
        root = ET.fromstring(page)
    except ET.ParseError as e:
        log.warning("bad feed XML: %s", e)
        return deals
    for it in root.iter():
        tag = it.tag.split("}")[-1]
        if tag not in ("item", "entry"):
            continue
        title = link = desc = ""
        for c in it:
            ct = c.tag.split("}")[-1]
            if ct == "title":
                title = (c.text or "").strip()
            elif ct == "link":
                link = (c.text or "").strip() or c.get("href", "")
            elif ct in ("description", "summary", "content"):
                desc = c.text or ""
        m = PRICE_RE.search(title) or PRICE_RE.search(desc)
        if title and link and m:
            deals.append({"title": title, "price": parse_price(m.group(1)), "brand": None,
                          "url": urllib.parse.urljoin(base_url, link)})
    return deals


def extract_shopify(page, base_url):
    """Shopify public storefront JSON: https://<store>/collections/<name>/products.json
    Prices are in the store's currency (assumed INR for Indian stores). Only items with
    compare_at_price > price (a real markdown) are returned, with discount_pct."""
    deals = []
    try:
        products = json.loads(page).get("products", [])
    except (ValueError, AttributeError):
        log.warning("not Shopify JSON: %s", base_url)
        return deals
    parts = urllib.parse.urlparse(base_url)
    root = f"{parts.scheme}://{parts.netloc}"
    for pr in products[:250]:
        best = None
        for v in pr.get("variants", []):
            price, was = parse_price(v.get("price")), parse_price(v.get("compare_at_price"))
            if v.get("available") is False or price is None or not was or was <= price:
                continue
            if best is None or price < best[0]:
                best = (price, was)
        if best and pr.get("title") and pr.get("handle"):
            deals.append({"title": pr["title"].strip(), "price": best[0], "brand": pr.get("vendor"),
                          "url": f'{root}/products/{pr["handle"]}',
                          "was": best[1], "discount_pct": round((1 - best[0] / best[1]) * 100)})
    return deals


def detect_kind(page, url):
    head = page.lstrip()[:600].lower()
    if "<rss" in head or "<feed" in head or "<?xml" in head:
        return "rss"
    if head.startswith("{") and '"products"' in page[:2000]:
        return "shopify"
    return "jsonld"


def with_params(url, **params):
    p = urllib.parse.urlparse(url)
    q = dict(urllib.parse.parse_qsl(p.query))
    q.update({k: str(v) for k, v in params.items()})
    return urllib.parse.urlunparse(p._replace(query=urllib.parse.urlencode(q)))


def fetch_source(src):
    kind = src.get("type", "auto")
    page_size = int(src.get("page_size", 60))
    max_pages = max(1, min(int(src.get("pages", 3)), 10))  # hard bound: never more than 10 requests
    url = with_params(src["url"], limit=page_size, page=1) if kind == "shopify" else src["url"]
    page = http_get(url)
    if kind == "auto":
        kind = detect_kind(page, src["url"])
    if kind == "shopify":
        deals, n_prod = extract_shopify(page, url), _count_products(page)
        for pg in range(2, max_pages + 1):
            if n_prod < page_size:  # last page reached
                break
            time.sleep(1)
            page = http_get(with_params(url, page=pg))
            n_prod = _count_products(page)
            deals += extract_shopify(page, url)
    else:
        deals = (extract_rss if kind == "rss" else extract_jsonld)(page, src["url"])
    for d in deals:
        d["source"] = src.get("name", src["url"])
        d["brand"] = d["brand"] or src.get("brand")
    log.info("source %-24s -> %d deals", src.get("name", src["url"]), len(deals))
    return deals


def _count_products(page):
    try:
        return len(json.loads(page).get("products", []))
    except (ValueError, AttributeError):
        return 0


# ---------- filtering ----------
def in_bands(price, bands):
    for b in bands:
        lo, hi = (float(x) for x in b.split("-"))
        if lo <= price <= hi:
            return True
    return False


def matches(deal, user, types_map):
    if not in_bands(deal["price"], user["price_bands"]):
        return False
    if deal.get("discount_pct") is not None and deal["discount_pct"] < user.get("min_discount_pct", 0):
        return False
    text = f'{deal["title"]} {deal.get("brand") or ""}'.lower()
    brands = [b.lower() for b in user.get("brands", [])]
    if brands and not any(re.search(r"\b" + re.escape(b) + r"\b", text) for b in brands):
        return False
    types = user.get("product_types", [])
    if types:
        kws = [k for t in types for k in types_map.get(t, [t])]
        if not any(re.search(r"\b" + re.escape(k.lower()), text) for k in kws):
            return False
    return True


def channel_ok(deal, ch, types_map):
    """Auto quality gate for the public channel. Needs a REAL markdown (was-price known)."""
    if not deal.get("discount_pct") or deal["discount_pct"] < ch.get("min_discount_pct", 30):
        return False
    return matches(deal, {"price_bands": ch.get("price_bands", ["0-5000"]), "brands": ch.get("brands", []),
                          "product_types": ch.get("product_types", [])}, types_map)


# ---------- affiliate ----------
def apply_affiliate(url, aff):
    if not aff.get("enabled"):
        return url, False
    host = urllib.parse.urlparse(url).netloc.lower()
    for rule in aff.get("rules", []):
        if rule["domain"] in host and rule.get("value") and not rule["value"].startswith("YOUR_"):
            p = urllib.parse.urlparse(url)
            q = urllib.parse.parse_qsl(p.query)
            q = [kv for kv in q if kv[0] != rule["param"]] + [(rule["param"], rule["value"])]
            return urllib.parse.urlunparse(p._replace(query=urllib.parse.urlencode(q))), True
    return url, False


# ---------- telegram ----------
def tg_send(token, chat_id, text):
    url = f"{TELEGRAM_API}/bot{token}/sendMessage"
    body = urllib.parse.urlencode({"chat_id": chat_id, "text": text, "parse_mode": "HTML",
                                   "disable_web_page_preview": "false"}).encode()
    for attempt in range(1, RETRIES + 1):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, data=body), timeout=20) as r:
                if json.loads(r.read()).get("ok"):
                    return True
        except urllib.error.HTTPError as e:
            detail = e.read().decode("utf-8", "replace")[:200]
            if e.code == 429:
                try:
                    wait = min(int(json.loads(detail).get("parameters", {}).get("retry_after", 5)), 30)
                except Exception:
                    wait = 5
                time.sleep(wait)
                continue
            if 400 <= e.code < 500:  # bad token / chat not started: retrying won't help
                log.error("Telegram rejected message for %s: %s %s", chat_id, e.code, detail)
                return False
            log.warning("Telegram %s (attempt %d): %s", e.code, attempt, detail)
        except Exception as e:  # noqa
            log.warning("Telegram error (attempt %d): %s", attempt, e)
        time.sleep(2 ** attempt)
    return False


def today_ist():
    return datetime.now(timezone(timedelta(hours=5, minutes=30))).strftime("%d %b %Y")


def fmt(deal, url, tagged, disclosure):
    t = f'🔥 <b>{html.escape(deal["title"][:150])}</b>\n💰 ₹{deal["price"]:,.0f}'
    if deal.get("was"):
        t = t.replace("💰", f'💰 <s>₹{deal["was"]:,.0f}</s> →', 1)
    if deal.get("discount_pct"):
        t += f' ({deal["discount_pct"]}% off)'
    if deal.get("brand"):
        t += f' · {html.escape(str(deal["brand"]))}'
    t += f'\n🛒 {html.escape(deal["source"])} · {today_ist()}\n<a href="{html.escape(url, quote=True)}">View deal</a>'
    if tagged and disclosure:
        t += f"\n<i>{html.escape(disclosure)}</i>"
    return t


# ---------- state ----------
def load_seen():
    try:
        return json.loads(SEEN_PATH.read_text())
    except FileNotFoundError:
        return {}
    except ValueError:
        log.error("seen.json is corrupt, starting fresh")
        return {}


def save_seen(seen, ttl_days):
    cutoff = time.time() - ttl_days * 86400
    seen = {k: v for k, v in seen.items() if v >= cutoff}
    SEEN_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = SEEN_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(seen, indent=0, sort_keys=True))
    tmp.replace(SEEN_PATH)


def parse_chat_ids(raw):
    out = {}
    for i, part in enumerate(p.strip() for p in raw.split(",") if p.strip()):
        name, _, cid = part.rpartition(":")
        out[name.strip().lower() or f"#{i}"] = cid.strip()
    return out


# ---------- main ----------
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--test", action="store_true")
    ap.add_argument("--probe", action="store_true", help="check every source URL and print what works (sends nothing)")
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

    token = os.environ.get("TELEGRAM_BOT_TOKEN", "")
    chat_ids = parse_chat_ids(os.environ.get("TELEGRAM_CHAT_IDS", ""))
    channel = os.environ.get("TELEGRAM_CHANNEL_ID", "").strip()
    if not (args.dry_run or args.probe) and (not token or not (chat_ids or channel)):
        log.error("Set TELEGRAM_BOT_TOKEN plus TELEGRAM_CHAT_IDS and/or TELEGRAM_CHANNEL_ID (or use --dry-run).")
        return 2

    if args.probe:
        cfg = json.loads(PREFS_PATH.read_text())
        urls = [(x.get("name", x["url"]), x) for x in cfg.get("sources", []) + cfg.get("probe_candidates", [])]
        rows = []
        for name, src in urls:
            try:
                n = len(fetch_source(src))
                rows.append(("OK" if n else "EMPTY", n, name, ""))
            except Exception as e:
                rows.append(("FAIL", 0, name, str(e)[:40]))
            time.sleep(1)
        lines = ["", "===== PROBE SUMMARY ====="] + [
            f"{st:5} {n:4d}  {name} {err}" for st, n, name, err in rows]
        print("\n".join(lines))
        summ = os.environ.get("GITHUB_STEP_SUMMARY")
        if summ:
            with open(summ, "a") as f:
                f.write("### Probe summary\n\n| Status | Deals | Source | Note |\n|---|---|---|---|\n")
                f.write("".join(f"| {st} | {n} | {name} | {err} |\n" for st, n, name, err in rows))
        return 0

    if args.test:
        ok = all([tg_send(token, c, "✅ Deal Alert Agent is connected. Alerts will show up here.")
                  for c in list(chat_ids.values()) + ([channel] if channel else [])])
        return 0 if ok else 1

    cfg = json.loads(PREFS_PATH.read_text())
    s = cfg.get("settings", {})
    types_map = cfg.get("product_type_keywords", {})
    aff = s.get("affiliate", {})
    cap = int(s.get("max_alerts_per_user_per_run", 10))
    sources = cfg.get("sources", [])

    deals, failed = [], 0
    for src in sources:
        if not src.get("enabled", True):
            continue
        try:
            deals += fetch_source(src)
        except Exception as e:  # one bad source must not kill the run
            failed += 1
            log.error("source %s failed: %s", src.get("name", src.get("url")), e)
    log.info("total deals fetched: %d", len(deals))

    seen = load_seen()
    sent = 0
    for user in cfg.get("users", []):
        name = user["name"].lower()
        cid = chat_ids.get(name)
        if not cid and not args.dry_run:
            log.warning("no chat id for user '%s' in TELEGRAM_CHAT_IDS, skipping", name)
            continue
        count = 0
        for d in deals:
            key = f'{name}|{d["url"]}|{d["price"]:.0f}'
            if key in seen or not matches(d, user, types_map):
                continue
            if count >= cap:
                break
            url, tagged = apply_affiliate(d["url"], aff)
            msg = fmt(d, url, tagged, aff.get("disclosure", "affiliate link"))
            if args.dry_run:
                print(f"--- to {name} ---\n{msg}\n")
                count += 1
                continue
            if tg_send(token, cid, msg):
                seen[key] = time.time()
                count += 1
                sent += 1
                time.sleep(1)  # stay well under Telegram rate limits
            else:
                log.error("send failed for %s, will retry next run", name)
                break
    # ----- public channel: automatic quality rules, no manual picking -----
    ch = s.get("channel", {})
    if ch.get("enabled") and (channel or args.dry_run):
        day_ago = time.time() - 86400
        today_posts = sum(1 for k, v in seen.items() if k.startswith("chan|") and v >= day_ago)
        room = min(int(ch.get("max_posts_per_run", 5)), int(ch.get("max_posts_per_day", 15)) - today_posts)
        log.info("channel: %d posts today, room for %d this run", today_posts, max(room, 0))
        eligible = [d for d in deals if channel_ok(d, ch, types_map) and f'chan|{d["url"]}|{d["price"]:.0f}' not in seen]
        eligible.sort(key=lambda d: -d["discount_pct"])  # stable: keeps store order on ties
        for d in eligible[:max(room, 0)]:
            url, tagged = apply_affiliate(d["url"], aff)
            msg = fmt(d, url, tagged, aff.get("disclosure", "affiliate link"))
            if args.dry_run:
                print(f"--- to CHANNEL ---\n{msg}\n")
            elif tg_send(token, channel, msg):
                seen[f'chan|{d["url"]}|{d["price"]:.0f}'] = time.time()
                sent += 1
                time.sleep(3)  # channels are rate limited harder than DMs
            else:
                log.error("channel post failed (is the bot an admin of the channel?), will retry next run")
                break
    if not args.dry_run:
        save_seen(seen, int(s.get("seen_ttl_days", 60)))
    log.info("done: %d alerts sent, %d/%d sources failed", sent, failed, len(sources))
    return 1 if sources and failed == len(sources) else 0


if __name__ == "__main__":
    sys.exit(main())
