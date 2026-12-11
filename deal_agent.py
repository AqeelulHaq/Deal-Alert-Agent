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
import argparse, html, json, logging, os, random, re, sys, time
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


def _lenient_rss(page, base_url, content):
    """Fallback for feeds that are not valid XML: pull <item> title/link with regexes."""
    deals = []
    for item in re.findall(r"<item[ >].*?</item>", page, re.S | re.I)[:100]:
        t = re.search(r"<title[^>]*>(.*?)</title>", item, re.S | re.I)
        l = re.search(r"<link[^>]*>(.*?)</link>", item, re.S | re.I)
        if not (t and l):
            continue
        title = html.unescape(re.sub(r"<!\[CDATA\[|\]\]>", "", t.group(1))).strip()
        link = re.sub(r"<!\[CDATA\[|\]\]>", "", l.group(1)).strip()
        m = PRICE_RE.search(title)
        if title and link.startswith("http") and (m or content):
            deals.append({"title": title, "price": parse_price(m.group(1)) if m else None, "brand": None,
                          "url": link, "kind": "content" if content else "deal"})
    return deals


def extract_rss(page, base_url, content=False):
    deals = []
    try:
        root = ET.fromstring(page)
    except ET.ParseError as e:
        log.warning("bad feed XML (%s), using lenient parser", e)
        return _lenient_rss(page, base_url, content)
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
        if title and link and (m or content):
            deals.append({"title": title, "price": parse_price(m.group(1)) if m else None, "brand": None,
                          "url": urllib.parse.urljoin(base_url, link),
                          "kind": "content" if content else "deal"})
    return deals


def _sized(src):
    """Shopify CDN can resize: ask for 800px wide so Telegram never rejects a huge photo."""
    if src and "cdn.shopify.com" in src and "width=" not in src:
        return src + ("&" if "?" in src else "?") + "width=800"
    return src


def extract_shopify(page, base_url, any_price=False):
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
        size_pos = next((o.get("position") for o in pr.get("options", [])
                         if str(o.get("name", "")).lower() == "size"), None)
        sizes = []
        for v in pr.get("variants", []):
            price, was = parse_price(v.get("price")), parse_price(v.get("compare_at_price"))
            if v.get("available") is False or price is None:
                continue
            if not was or was <= price:
                if not any_price:
                    continue
                was = None  # full-price item, only kept for digest mode
            if size_pos and v.get(f"option{size_pos}") and v[f"option{size_pos}"] not in sizes:
                sizes.append(v[f"option{size_pos}"])
            if best is None or price < best[0]:
                best = (price, was)
        if best and pr.get("title") and pr.get("handle"):
            imgs = pr.get("images") or []
            tags = pr.get("tags", [])
            tags = tags if isinstance(tags, list) else str(tags).split(",")
            deals.append({"title": pr["title"].strip(), "price": best[0], "brand": pr.get("vendor"),
                          "url": f'{root}/products/{pr["handle"]}', "was": best[1],
                          "full_price": best[1] is None, "kind": "deal",
                          "discount_pct": round((1 - best[0] / best[1]) * 100) if best[1] else None,
                          "image": _sized(imgs[0].get("src")) if imgs and isinstance(imgs[0], dict) else None,
                          "sizes": sizes[:8], "ptype": str(pr.get("product_type") or ""),
                          "tags": " ".join(t.strip() for t in tags)[:200]})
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
        deals, n_prod = extract_shopify(page, url, src.get("any_price", False)), _count_products(page)
        for pg in range(2, max_pages + 1):
            if n_prod < page_size:  # last page reached
                break
            time.sleep(1)
            page = http_get(with_params(url, page=pg))
            n_prod = _count_products(page)
            deals += extract_shopify(page, url, src.get("any_price", False))
    else:
        deals = extract_rss(page, src["url"], src.get("content", False)) if kind == "rss" \
            else extract_jsonld(page, src["url"])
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
    if deal.get("kind") == "content" or deal["price"] is None:
        return False
    if deal.get("full_price") and not user.get("allow_full_price", False):
        return False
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
    """Hard gate for the public channel: real markdown, floor price, image, bands."""
    pct = deal.get("discount_pct")
    if not pct or pct < ch.get("min_discount_pct", 30):
        return False
    if deal["price"] < ch.get("min_price", 399) and pct < ch.get("floor_override_discount_pct", 60):
        return False
    if ch.get("require_image", True) and not deal.get("image"):
        return False
    text = f'{deal["title"]} {deal.get("ptype", "")} {deal.get("tags", "")}'.lower()
    if any(re.search(r"\b" + re.escape(k.lower()), text) for k in ch.get("blocked_keywords", [])):
        return False  # boring stuff (slides, socks, cables...) never goes to the channel
    return matches(deal, {"price_bands": ch.get("price_bands", ["0-5000"]), "brands": ch.get("brands", []),
                          "product_types": ch.get("product_types", [])}, types_map)


def score_deal(deal, ch, src_weight=0):
    sc = ch.get("scoring", {})
    text = f'{deal["title"]} {deal.get("ptype", "")} {deal.get("tags", "")}'.lower()
    score = min(deal["discount_pct"], 70) * sc.get("discount_weight", 1.0)
    score += min(deal["price"], 3000) / 3000 * sc.get("price_level_points", 15)  # pricier = less "junk"
    brand = f'{deal.get("brand") or ""} {deal["title"]}'.lower()
    if any(b.lower() in brand for b in ch.get("priority_brands", [])):
        score += sc.get("brand_points", 25)
    hits = sum(1 for k in ch.get("trend_keywords", []) if re.search(r"\b" + re.escape(k.lower()), text))
    score += min(hits, 2) * sc.get("trend_points", 12)
    return score + src_weight


def pick_varied(eligible, ch, types_map, n):
    """Greedy best-score-first, but capped per store, brand, category and title -> curated look."""
    lim = {"source": ch.get("max_per_store", 2), "brand": ch.get("max_per_brand", 2),
           "cat": ch.get("max_per_category", 2)}
    cnt = {"source": {}, "brand": {}, "cat": {}}
    titles, out = set(), []
    for d in sorted(eligible, key=lambda d: -d["score"]):
        if len(out) >= n:
            break
        keys = {"source": d["source"], "brand": str(d.get("brand") or "?").lower(),
                "cat": category_of(d, types_map)}
        tkey = re.sub(r"[^a-z0-9]", "", d["title"].lower())
        if tkey in titles or any(cnt[k].get(v, 0) >= lim[k] for k, v in keys.items() if v not in ("?", "other")):
            continue
        titles.add(tkey)
        for k, v in keys.items():
            cnt[k][v] = cnt[k].get(v, 0) + 1
        out.append(d)
    return out


# ---------- digest (many links per message, no discount needed) ----------
def now_ist_label():
    return datetime.now(timezone(timedelta(hours=5, minutes=30))).strftime("%d %b %Y, %I:%M %p IST")


def dig_key(d):
    return f'dig|{d["url"]}' + (f'|{d["price"]:.0f}' if d.get("price") is not None else "")


def digest_line(d):
    if d.get("kind") == "content":
        return f'• <a href="{html.escape(d["url"], quote=True)}">{html.escape(d["title"][:110])}</a> <i>({html.escape(d["source"])})</i>'
    brand = str(d.get("brand") or "").strip()
    title = d["title"][:80]
    if brand and not title.lower().startswith(brand.lower()):
        title = f"{brand} - {title}"
    price = f'₹{d["price"]:,.0f}'
    if d.get("was"):
        price = f'<s>₹{d["was"]:,.0f}</s> {price} ({d["discount_pct"]}% off)'
    return f'• <a href="{html.escape(d["url"], quote=True)}">{html.escape(title)}</a> - {price}'


def pick_digest(deals, dg, seen):
    """Random-ish but bounded pick: per-source cap, no duplicate titles, products + content mix."""
    rnd = random.Random()
    bands = dg.get("price_bands", ["0-5000"])
    blocked = [k.lower() for k in dg.get("blocked_keywords", [])]
    pool = []
    for d in deals:
        if dig_key(d) in seen:
            continue
        text = d["title"].lower()
        if any(re.search(r"\b" + re.escape(k), text) for k in blocked):
            continue
        if d.get("kind") != "content":
            if d["price"] is None or not in_bands(d["price"], bands) or d["price"] < dg.get("min_price", 0):
                continue
        # score = a little discount/brand preference + randomness, so runs rotate through the catalog
        d["_s"] = rnd.random() * 40 + (d.get("discount_pct") or 0) * dg.get("discount_bias", 0.3)
        if d.get("image"):
            d["_s"] += dg.get("photo_bonus", 30)  # photo posts look better, so favor them
        pool.append(d)
    pool.sort(key=lambda d: -d["_s"])
    want_content = int(dg.get("content_links_per_run", 6))
    want_total = int(dg.get("links_per_run", 25))
    cap = int(dg.get("max_per_source", 4))
    per, titles, products, content = {}, set(), [], []
    for d in pool:
        is_c = d.get("kind") == "content"
        if is_c and len(content) >= want_content:
            continue
        if not is_c and len(products) >= want_total - want_content:
            continue
        tk = re.sub(r"[^a-z0-9]", "", d["title"].lower())
        if tk in titles or per.get(d["source"], 0) >= (cap + (3 if is_c else 0)):
            continue
        titles.add(tk)
        per[d["source"]] = per.get(d["source"], 0) + 1
        (content if is_c else products).append(d)
    return products, content


def digest_messages(products, content, per_message):
    """Chunk into messages (<=per_message links, <4000 chars). Returns [(text, [deals])]."""
    head = f"🛍 <b>Fresh finds</b> · {now_ist_label()}"
    msgs = []
    for title, items in (("Products", products), ("Trend reads", content)):
        for i in range(0, len(items), per_message):
            chunk = items[i:i + per_message]
            while chunk:
                lines = [digest_line(d) for d in chunk]
                text = f"{head}\n<b>{title}</b>\n\n" + "\n".join(lines)
                if len(text) <= 3900:
                    break
                chunk = chunk[:-1]
            msgs.append((text, chunk))
    return msgs


def run_digest(dg, deals, seen, token, channel, dry_run, types_map=None):
    """Post 1-4 digest messages with 20+ links. Returns number of messages sent."""
    now = time.time()
    msgs_today = sum(1 for k, v in seen.items() if k.startswith("digmsg|") and v >= now - 86400)
    room = int(dg.get("max_messages_per_day", 60)) - msgs_today
    products, content = pick_digest(deals, dg, seen)
    total = len(products) + len(content)
    log.info("digest: %d new links available (%d products, %d content), %d msgs left today",
             total, len(products), len(content), room)
    if total < int(dg.get("min_links_to_post", 8)):
        log.warning("digest: only %d new links, below min_links_to_post, skipping this run", total)
        return 0
    max_msgs = int(dg.get("max_messages_per_run", 30))
    photo_sleep = float(dg.get("photo_sleep_seconds", 3.5))  # ~17 msgs/min, under Telegram's 20/min channel limit
    sent, now_seen = 0, []

    def done(d):
        seen[dig_key(d)] = now

    def send_text(text, items):
        nonlocal sent
        if sent >= min(max_msgs, max(room, 0)):
            log.warning("digest: message cap reached")
            return False
        if dry_run:
            print(f"--- digest text message ({len(items)} links) ---\n{text}\n")
            sent += 1
            return True
        if not tg_send(token, channel, text, no_preview=True):
            log.error("digest text post failed (is the bot an admin of the channel?), will retry next run")
            return False
        for d in items:
            done(d)
        seen[f"digmsg|{now:.0f}|{sent}"] = now
        sent += 1
        time.sleep(3)
        return True

    no_photo = []
    if dg.get("products_as_photos", True):
        for d in products:
            if not d.get("image"):
                no_photo.append(d)
                continue
            if sent >= min(max_msgs, max(room, 0)):
                log.warning("digest: message cap reached")
                break
            caption = fmt(d, d["url"], False, "", types_map)
            if dry_run:
                print(f"--- digest PHOTO {d['image']} ---\n{caption}\n")
                sent += 1
                continue
            if tg_send(token, channel, caption, photo=d["image"]):
                done(d)
                seen[f"digmsg|{now:.0f}|{sent}"] = now
                sent += 1
                time.sleep(photo_sleep)
            else:
                log.info("photo failed for %s, will use a text link instead", d["url"])
                no_photo.append(d)
    else:
        no_photo = list(products)
    for text, items in digest_messages(no_photo, content, int(dg.get("links_per_message", 9))):
        if not send_text(text, items):
            break
    return sent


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
def tg_send(token, chat_id, text, photo=None, no_preview=False):
    if photo:
        url = f"{TELEGRAM_API}/bot{token}/sendPhoto"
        body = urllib.parse.urlencode({"chat_id": chat_id, "photo": photo, "caption": text,
                                       "parse_mode": "HTML"}).encode()
    else:
        url = f"{TELEGRAM_API}/bot{token}/sendMessage"
        body = urllib.parse.urlencode({"chat_id": chat_id, "text": text, "parse_mode": "HTML",
                                       "disable_web_page_preview": "true" if no_preview else "false"}).encode()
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


def category_of(deal, types_map):
    text = f'{deal["title"]} {deal.get("ptype", "")} {deal.get("tags", "")}'.lower()
    for cat, kws in types_map.items():
        if any(re.search(r"\b" + re.escape(k.lower()), text) for k in kws):
            return cat
    return "other"


def fmt(deal, url, tagged, disclosure, types_map=None):
    brand = str(deal.get("brand") or "").strip()
    title = deal["title"][:120]
    if brand and not title.lower().startswith(brand.lower()):
        title = f"{brand} - {title}"
    t = f"🔥 <b>{html.escape(title)}</b>\n"
    if deal.get("was"):
        t += f'<s>₹{deal["was"]:,.0f}</s> → <b>₹{deal["price"]:,.0f}</b>'
    else:
        t += f'💰 <b>₹{deal["price"]:,.0f}</b>'
    if deal.get("discount_pct"):
        t += f' · <b>{deal["discount_pct"]}% OFF</b>'
    cat = category_of(deal, types_map or {})
    info = [cat.title()] if cat != "other" else []
    if deal.get("sizes"):
        info.append("Sizes: " + " ".join(str(x) for x in deal["sizes"]))
    if info:
        t += "\n👕 " + " · ".join(html.escape(i) for i in info)
    t += f'\n🛒 {html.escape(deal["source"])} · {today_ist()}'
    tags = ["sale"] + ([cat] if cat != "other" else [])
    if brand:
        tags.insert(0, re.sub(r"[^A-Za-z0-9]", "", brand))
    t += "\n" + " ".join(f"#{x}" for x in tags if x)
    t += f'\n<a href="{html.escape(url, quote=True)}">View deal</a>'
    if tagged and disclosure:
        t += f"\n<i>{html.escape(disclosure)}</i>"
    return t


def send_deal(token, chat_id, deal, msg):
    """Photo + caption when the deal has an image; falls back to plain text."""
    if deal.get("image") and len(msg) <= 1000:
        if tg_send(token, chat_id, msg, photo=deal["image"]):
            return True
        log.info("photo send failed, falling back to text")
    return tg_send(token, chat_id, msg)


# ---------- state ----------
def load_seen():
    try:
        return json.loads(SEEN_PATH.read_text())
    except FileNotFoundError:
        return {}
    except ValueError:
        log.error("seen.json is corrupt, starting fresh")
        return {}


def save_seen(seen, ttl_days, digest_ttl_days=21):
    now = time.time()
    seen = {k: v for k, v in seen.items()
            if v >= now - (digest_ttl_days if k.startswith(("dig|", "digmsg|")) else ttl_days) * 86400}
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
        digest_on = bool(cfg.get("settings", {}).get("digest", {}).get("enabled"))
        urls = [(x.get("name", x["url"]), dict(x, any_price=digest_on))
                for x in cfg.get("sources", []) if x.get("enabled", True)] + \
               [(x.get("name", x["url"]) + " (candidate)", dict(x, any_price=digest_on))
                for x in cfg.get("probe_candidates", [])]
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

    dg = s.get("digest", {})
    digest_on = bool(dg.get("enabled")) and bool(channel or args.dry_run)
    deals, failed = [], 0
    for src in sources:
        if not src.get("enabled", True):
            continue
        if src.get("content") and not digest_on:
            continue  # content feeds are only used by the digest
        try:
            deals += fetch_source(dict(src, any_price=True) if digest_on and src.get("type") != "rss" else src)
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
            if d.get("kind") == "content":
                continue
            key = f'{name}|{d["url"]}|{d["price"]:.0f}'
            if key in seen or not matches(d, user, types_map):
                continue
            if count >= cap:
                break
            url, tagged = apply_affiliate(d["url"], aff)
            msg = fmt(d, url, tagged, aff.get("disclosure", "affiliate link"), types_map)
            if args.dry_run:
                print(f"--- to {name} ---\n{msg}\n")
                count += 1
                continue
            if send_deal(token, cid, d, msg):
                seen[key] = time.time()
                count += 1
                sent += 1
                time.sleep(1)  # stay well under Telegram rate limits
            else:
                log.error("send failed for %s, will retry next run", name)
                break
    if digest_on:
        sent += run_digest(dg, deals, seen, token, channel, args.dry_run, types_map)

    # ----- public channel: automatic quality rules, no manual picking -----
    ch = s.get("channel", {})
    if ch.get("enabled") and (channel or args.dry_run):
        day_ago = time.time() - 86400
        today_posts = sum(1 for k, v in seen.items() if k.startswith("chan|") and v >= day_ago)
        room = min(int(ch.get("max_posts_per_run", 5)), int(ch.get("max_posts_per_day", 15)) - today_posts)
        log.info("channel: %d posts today, room for %d this run", today_posts, max(room, 0))
        weights = {x.get("name"): x.get("weight", 0) for x in sources}
        eligible = [d for d in deals if channel_ok(d, ch, types_map) and f'chan|{d["url"]}|{d["price"]:.0f}' not in seen]
        for d in eligible:
            d["score"] = score_deal(d, ch, weights.get(d["source"], 0))
        picks = pick_varied(eligible, ch, types_map, max(room, 0))
        log.info("channel: %d eligible, %d picked after scoring + variety limits", len(eligible), len(picks))
        for d in picks:
            url, tagged = apply_affiliate(d["url"], aff)
            msg = fmt(d, url, tagged, aff.get("disclosure", "affiliate link"), types_map)
            if args.dry_run:
                print(f"--- to CHANNEL ---\n{msg}\n")
            elif send_deal(token, channel, d, msg):
                seen[f'chan|{d["url"]}|{d["price"]:.0f}'] = time.time()
                sent += 1
                time.sleep(3)  # channels are rate limited harder than DMs
            else:
                log.error("channel post failed (is the bot an admin of the channel?), will retry next run")
                break
    if not args.dry_run:
        save_seen(seen, int(s.get("seen_ttl_days", 60)), int(s.get("digest", {}).get("seen_ttl_days", 21)))
    log.info("done: %d alerts sent, %d/%d sources failed", sent, failed, len(sources))
    return 1 if sources and failed == len(sources) else 0


if __name__ == "__main__":
    sys.exit(main())
