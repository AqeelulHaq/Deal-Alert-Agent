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

class H(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def do_GET(self):
        if self.path == "/boom":
            self.send_response(500); self.end_headers(); return
        body = (RSS if self.path == "/feed" else PAGE).encode()
        self.send_response(200); self.end_headers(); self.wfile.write(body)
    def do_POST(self):
        n = int(self.headers["Content-Length"]); SENT.append(self.rfile.read(n).decode())
        self.send_response(200); self.end_headers(); self.wfile.write(b'{"ok":true}')

srv = HTTPServer(("127.0.0.1", 0), H); port = srv.server_port
threading.Thread(target=srv.serve_forever, daemon=True).start()
b = f"http://127.0.0.1:{port}"
prefs = json.loads((ROOT / "preferences.json").read_text())
prefs["settings"]["affiliate"].update(enabled=True)
prefs["settings"]["affiliate"]["rules"][0]["value"] = "mytag-21"
prefs["sources"] = [
  {"name": "shop", "url": b + "/shop", "type": "jsonld", "brand": "Puma"},
  {"name": "feed", "url": b + "/feed", "type": "auto"},
  {"name": "broken", "url": b + "/boom", "type": "auto"}]
d = tempfile.mkdtemp(); (Path(d) / "p.json").write_text(json.dumps(prefs))
env = dict(os.environ, PREFS_PATH=f"{d}/p.json", SEEN_PATH=f"{d}/seen.json", TELEGRAM_API=b,
           TELEGRAM_BOT_TOKEN="T", TELEGRAM_CHAT_IDS="sony:1,friend1:2")
def run(*a):
    return subprocess.run([sys.executable, str(ROOT / "deal_agent.py"), *a], env=env, capture_output=True, text=True)
r = run(); print(r.stderr[-900:]); print("rc", r.returncode)
texts = [json.loads(json.dumps(dict(x.split("=", 1) for x in s.split("&")))) for s in SENT]
import urllib.parse as u
msgs = [(u.unquote_plus(t["chat_id"]), u.unquote_plus(t["text"])) for t in texts]
for m in msgs: print(m[0], "|", m[1].replace("\n", " / "))
chats = [m[0] for m in msgs]
assert any("Softride" in m[1] for m in msgs if m[0] == "1"), "sony should get Puma shoes 899"
assert not any("Pricey" in m[1] or "USD" in m[1] for m in msgs), "price/currency filter"
assert not any("Watch" in m[1] for m in msgs if m[0] == "1"), "sony didn't pick watches"
assert any("Air Max" in m[1] and "tag=mytag-21" in m[1] and "Affiliate" in m[1] for m in msgs if m[0] == "1")
assert not any("Air Max" in m[1] for m in msgs if m[0] == "2"), "friend1 only likes Puma"
n = len(SENT); r2 = run(); assert len(SENT) == n, "dedupe failed"; print("rerun sent 0 new: OK")
SENT.clear(); assert run("--test").returncode == 0 and len(SENT) == 2; print("--test OK")
print("ALL PASSED")
