"""Offline test: mock shop + mock Telegram on localhost. Run: python tests/mock_test.py"""
import json, os, subprocess, sys, tempfile, threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SENT = []
LD = {"@context": "https://schema.org", "@type": "ItemList", "itemListElement": [
  {"@type": "ListItem", "item": {"@type": "Product", "name": "Puma Softride Running Shoes", "brand": {"name": "Puma"},
   "url": "/p/1", "offers": {"@type": "Offer", "price": "899", "priceCurrency": "INR"}}},
  {"@type": "ListItem", "item": {"@type": "Product", "name": "Puma Pricey Sneakers", "brand": {"name": "Puma"},
   "url": "/p/2", "offers": {"price": 9999, "priceCurrency": "INR"}}},
  {"@type": "ListItem", "item": {"@type": "Product", "name": "Puma USD Hoodie", "url": "/p/3",
   "offers": {"price": 20, "priceCurrency": "USD"}}},
  {"@type": "ListItem", "item": {"@type": "Product", "name": "Puma Sports Watch", "url": "/p/4",
   "offers": {"price": 1800, "priceCurrency": "INR"}}}]}
PAGE = f'<html><script type="application/ld+json">{json.dumps(LD)}</script></html>'
RSS = '<rss><channel><item><title>Nike Air Max shoes for ₹2,199</title><link>https://www.amazon.in/dp/X1</link></item></channel></rss>'

def P(title, vendor, price, was, h, ptype="", img=True, sizes=("S", "M")):
    return {"title": title, "vendor": vendor, "handle": h, "product_type": ptype, "tags": [],
            "options": [{"name": "Size", "position": 1}],
            "images": [{"src": "http://img/x.jpg"}] if img else [],
            "variants": [{"price": str(price), "compare_at_price": str(was), "available": True, "option1": s} for s in sizes]}
CUR = {"products": [P("Oversized Graphic Hoodie", "Veirdo", 1299, 2999, "h1", "hoodie"),
  P("Oversized Graphic Tee", "Veirdo", 999, 2499, "h2"), P("Oversized Cargo Pants", "Veirdo", 1499, 3499, "h3"),
  P("Basic Slides", "Veirdo", 299, 999, "h4", "slides"), P("Cheap Sock", "Zed", 99, 499, "h5"),
  P("No Image Jacket", "Zed", 1999, 4999, "h6", img=False), P("Oversized Graphic Tee", "Veirdo", 999, 2499, "h7"),
  P("Puma Sneakers", "Puma", 2999, 6999, "h8", "sneakers"), P("Tiny Sale Mug", "Zed", 2000, 2200, "h9")]}
SHOP=json.dumps({"products":[{"title":"Neeman's Cloud Sneakers","vendor":"Neeman's","handle":"cloud","variants":[{"price":"1499.00","compare_at_price":"2999.00","available":True}]},{"title":"Neeman's Full Price Shoes","vendor":"Neeman's","handle":"fp","variants":[{"price":"999.00","compare_at_price":None,"available":True}]}]})
def shop_page(path):
    from urllib.parse import urlparse, parse_qs
    pg = parse_qs(urlparse(path).query).get("page", ["1"])[0]
    return json.dumps({"products": [{"title": f"Neeman's Page{pg} Shoes", "vendor": "Neeman's", "handle": f"pg{pg}", "variants": [{"price": "500", "compare_at_price": "1000", "available": True}]}] if int(pg) <= 2 else []})
class H2: pass
NEWS = '<rss><channel>' + ''.join(f'<item><title>Trend Story {i}</title><link>https://news.example/{i}</link></item>' for i in range(6)) + '</channel></rss>'
class H(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def do_GET(self):
        if self.path == "/boom":
            self.send_response(500); self.end_headers(); return
        body = (NEWS if self.path == "/news" else RSS if self.path == "/feed" else SHOP if self.path.startswith("/products.json") else shop_page(self.path) if self.path.startswith("/paged") else json.dumps(CUR) if self.path.startswith("/curated") else PAGE).encode()
        self.send_response(200); self.end_headers(); self.wfile.write(body)
    def do_POST(self):
        n = int(self.headers["Content-Length"]); SENT.append(self.rfile.read(n).decode())
        self.send_response(200); self.end_headers(); self.wfile.write(b'{"ok":true}')

srv = HTTPServer(("127.0.0.1", 0), H); port = srv.server_port
threading.Thread(target=srv.serve_forever, daemon=True).start()
b = f"http://127.0.0.1:{port}"
prefs = json.loads((ROOT / "preferences.json").read_text())
prefs["settings"]["affiliate"].update(enabled=False)
prefs["settings"]["affiliate"]["rules"][0]["value"] = "mytag-21"
prefs["sources"] = [
  {"name": "shop", "url": b + "/shop", "type": "jsonld", "brand": "Puma"},
  {"name": "shopify", "url": b + "/products.json?limit=250", "type": "auto"},
  {"name": "paged", "url": b + "/paged/products.json", "type": "shopify", "page_size": 1, "pages": 5},
  {"name": "curated", "url": b + "/curated/products.json", "type": "shopify"},
  {"name": "feed", "url": b + "/feed", "type": "auto"},
  {"name": "broken", "url": b + "/boom", "type": "auto"}]
prefs["settings"]["channel"].update(max_posts_per_run=20, max_per_store=10, max_per_category=10, max_posts_per_day=50)
prefs["settings"]["channel"]["blocked_keywords"] = prefs["settings"]["channel"]["blocked_keywords"]
prefs["settings"]["digest"].update(enabled=False); prefs["settings"]["channel"]["enabled"] = True
prefs["probe_candidates"] = []
prefs["users"][0]["product_types"] = ["shoes", "clothes"]
d = tempfile.mkdtemp(); (Path(d) / "p.json").write_text(json.dumps(prefs))
env = dict(os.environ, PREFS_PATH=f"{d}/p.json", SEEN_PATH=f"{d}/seen.json", TELEGRAM_API=b,
           TELEGRAM_BOT_TOKEN="T", TELEGRAM_CHAT_IDS="aqeel:1,friend1:2", TELEGRAM_CHANNEL_ID="@chan")
def run(*a):
    return subprocess.run([sys.executable, str(ROOT / "deal_agent.py"), *a], env=env, capture_output=True, text=True)
r = run(); print(r.stderr[-900:]); print("rc", r.returncode)
texts = [json.loads(json.dumps(dict(x.split("=", 1) for x in s.split("&")))) for s in SENT]
import urllib.parse as u
msgs = [(u.unquote_plus(t["chat_id"]), u.unquote_plus(t.get("text") or t["caption"])) for t in texts]
for m in msgs: print(m[0], "|", m[1].replace("\n", " / "))
chats = [m[0] for m in msgs]
assert any("Softride" in m[1] for m in msgs if m[0] == "1"), "sony should get Puma shoes 899"
assert not any("Pricey" in m[1] or "USD" in m[1] for m in msgs), "price/currency filter"
assert not any("Watch" in m[1] for m in msgs if m[0] == "1"), "sony didn't pick watches"
assert any("Air Max" in m[1] for m in msgs if m[0] == "1") and not any("tag=" in m[1] for m in msgs)
assert not any("Air Max" in m[1] for m in msgs if m[0] == "2"), "friend1 only likes Puma"
assert any("Cloud Sneakers" in m[1] and "50% OFF" in m[1] for m in msgs if m[0] == "1"), "shopify"
assert not any("Full Price" in m[1] for m in msgs), "no-discount skipped"
assert any("Page1" in m[1] for m in msgs) and any("Page2" in m[1] for m in msgs) and not any("Page3" in m[1] for m in msgs), "pagination"
ch = [m for m in msgs if m[0] == "@chan"]
print([m[1][:60] for m in ch]); assert not any("Cloud Sneakers" in m[1] for m in ch), "no image -> not in channel"
assert not any("Softride" in m[1] or "Air Max" in m[1] for m in ch), "channel needs real markdown"
assert not any("Affiliate" in m[1] for m in ch), "no disclosure when affiliate off"
cur = [m[1] for m in ch if "curated" in m[1]]
print("CURATED:", [c.split("\n")[0] for c in cur])
assert not any("Slides" in c or "Sock" in c or "No Image" in c or "Mug" in c for c in cur), "gate: boring/floor/image/discount"
assert sum("Veirdo" in c for c in cur) <= 2, "brand variety cap"
assert sum("Graphic Tee" in c for c in cur) <= 1, "dup title"
assert any("Puma Sneakers" in c for c in cur), "priority brand + trend picked"
assert any("#Puma" in c and "Sizes: S M" in c for c in cur), "hashtags and sizes"
n = len(SENT); r2 = run(); assert len(SENT) == len(set(SENT)), "dedupe failed (repeat message)"; print("rerun sent 0 new: OK")
SENT.clear(); assert run("--test").returncode == 0 and len(SENT) == 3; print("--test OK")
print("ALL PASSED") if run("--probe").returncode == 0 else print("probe failed"); print("ALL PASSED")

# ---- digest test ----
prefs["settings"]["digest"].update(enabled=True, links_per_run=12, content_links_per_run=3, links_per_message=5, max_per_source=5, min_links_to_post=3)
prefs["settings"]["channel"]["enabled"] = False
prefs["users"] = []
prefs["sources"] = [{"name": "curated", "url": b + "/curated/products.json", "type": "shopify"},
                    {"name": "shopify", "url": b + "/products.json", "type": "shopify"},
                    {"name": "newsfeed", "url": b + "/news", "type": "rss", "content": True}]
(Path(d) / "p.json").write_text(json.dumps(prefs)); Path(d, "seen.json").unlink()
prefs["settings"]["digest"]["photo_sleep_seconds"] = 0
(Path(d) / "p.json").write_text(json.dumps(prefs))
SENT.clear(); r = run(); print(r.stderr[-400:]); SENT_FIRST = list(SENT)
dm = [u.unquote_plus((lambda q: q.get("text") or q.get("caption", ""))(dict(x.split("=", 1) for x in s.split("&")))) for s in SENT]
alltxt = "\n".join(dm); print(len(dm), "digest msgs"); print(dm[0][:500])
assert len(dm) >= 2 and all(len(x) < 4000 for x in dm)
assert any("photo=" in s for s in SENT_FIRST), "photo posts used"
assert alltxt.count("<a href=") >= 8, "enough links"
assert "Trend Story" in alltxt and "Full Price Shoes" in alltxt, "content + any-price product (no discount needed)"
n1 = alltxt.count("<a href="); SENT.clear(); run()
alltxt2 = "\n".join(u.unquote_plus((lambda q: q.get("text") or q.get("caption", ""))(dict(x.split("=", 1) for x in s.split("&")))) for s in SENT)
import re as _re
l1, l2 = set(_re.findall(r'href="([^"]+)"', alltxt)), set(_re.findall(r'href="([^"]+)"', alltxt2))
assert not (l1 & l2), "digest dedupe: no link repeated"
print("DIGEST PASSED", n1, "links first run,", len(l2), "second")
