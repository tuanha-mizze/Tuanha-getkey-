"""Web getkey + bot Telegram. Cần biến môi trường BOT_TOKEN và BASE_URL."""
import os
import re
import secrets
import sqlite3
import threading
import time
from datetime import datetime, timedelta, timezone

from urllib.parse import quote

import requests
from flask import Flask, redirect, render_template_string, request
from waitress import serve

BOT_TOKEN = os.environ["BOT_TOKEN"]
PORT = int(os.getenv("PORT", "5000"))
BASE_URL = (os.getenv("BASE_URL") or "").strip().rstrip("/")
if not BASE_URL or "127.0.0.1" in BASE_URL:
    BASE_URL = "https://tuanha-getkey.onrender.com"
print("BASE_URL =", BASE_URL)
API = f"https://api.telegram.org/bot{BOT_TOKEN}"
DB = "mizze.db"
ONTOP_KEY = os.environ["ONTOP_API_KEY"].strip()
BUMX_KEY = os.environ["BUMX_API_KEY"].strip()
CATS = {"proxy": "Proxy Mizze", "tipa": "Tipa Mizze", "troll": "Troll Mizze"}
PROVIDERS = {"ontop": "Ontop", "bumx": "Bumx"}
MIN_SECONDS = 40          # về nhanh hơn mức này coi như chưa vượt link
LINK_TTL = 10 * 60        # link sống 10 phút
KEY_TTL = 24 * 60 * 60    # key sống 24 giờ
VN = timezone(timedelta(hours=7))

app = Flask(__name__)


def db(sql, args=()):
    con = sqlite3.connect(DB, timeout=10)
    try:
        with con:
            return con.execute(sql, args).fetchall()
    finally:
        con.close()


def fmt(ts):
    return datetime.fromtimestamp(ts, VN).strftime("%H:%M ngày %d/%m/%Y")


# ---------- Web ----------
PAGE = """<!doctype html>
<html lang="vi"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>MIZZE</title>
<link href="https://fonts.googleapis.com/css2?family=Be+Vietnam+Pro:wght@400;700&display=swap" rel="stylesheet">
<style>
body{margin:0;min-height:100vh;display:grid;place-items:center;color:#f3f0ff;
  background:radial-gradient(circle at 50% 0,#5b2bd6 0,#1a0f3d 45%,#0d0821 100%);
  font-family:'Be Vietnam Pro',system-ui,sans-serif}
main{width:min(88vw,400px);border:1px solid #8b6cff66;border-radius:22px;
  background:#ffffff0f;box-shadow:0 0 45px #7c4dff55;text-align:center}
header,section{padding:26px 22px}
header::before{content:"M";display:grid;place-items:center;width:64px;height:64px;margin:0 auto 14px;
  border-radius:20px;background:linear-gradient(135deg,#ff5fa2,#7c4dff);font:700 2rem system-ui,sans-serif}
section{border-top:1px dashed #8b6cff88}
h1{margin:0 0 8px;font-size:1.8rem;letter-spacing:.04em}
p{margin:0;line-height:1.6;color:#cfc6f5}
code{display:block;margin-bottom:16px;padding:14px;border-radius:12px;background:#00000066;
  color:#7ffbd0;font-size:1.05rem;font-weight:700;word-break:break-all}
button{width:100%;padding:14px;border:0;border-radius:12px;color:#fff;cursor:pointer;
  background:linear-gradient(90deg,#ff5fa2,#7c4dff);font:700 1rem 'Be Vietnam Pro',system-ui,sans-serif}
</style></head><body><main>
<header><h1>{{ title }}</h1><p>{{ note }}</p></header>
{% if key %}
<section><code id="k">{{ key }}</code><button onclick="copyKey(this)">Sao chép key</button></section>
<script>
function copyKey(b){
  navigator.clipboard.writeText(document.getElementById('k').textContent)
    .then(()=>b.textContent='Đã sao chép')
    .catch(()=>b.textContent='Hãy nhấn giữ key để chép');
}
</script>
{% endif %}
</main></body></html>"""


def page(title, note, key=None, status=200):
    return render_template_string(PAGE, title=title, note=note, key=key), status


@app.get("/")
def home():
    return page("MIZZE", "Mở bot Telegram và gõ /getkey để nhận link.")


def short_url(provider, dest):
    ontop = f"https://ontops.link/st?apikey={ONTOP_KEY}&url={quote(dest, safe='')}"
    if provider == "ontop":
        return ontop
    return ("https://linkfree.click/s/link/quicklink"
            f"?api={BUMX_KEY}&url={quote(dest, safe='')}&linkduphong={quote(ontop, safe='')}")


def find_link(data, dest):
    """Tìm link rút gọn trong JSON trả về, ưu tiên trường có chữ short."""
    found = []
    def walk(x, name=""):
        if isinstance(x, dict):
            for k, v in x.items():
                walk(v, k.lower())
        elif isinstance(x, list):
            for v in x:
                walk(v, name)
        elif isinstance(x, str) and x.startswith("http") and x != dest and "yourlink" not in x:
            found.append(("short" not in name, x))
    walk(data)
    return min(found, key=lambda f: f[0])[1] if found else None


def ontop_link(dest):
    try:
        r = requests.get("https://api-management.ontops.link/api/public/create-short-link",
                         params={"apikey": ONTOP_KEY, "url": dest}, timeout=15)
        link = find_link(r.json(), dest)
        if not link:  # in ra để xem cấu trúc trả về, đã che key
            print("Ontop trả về:", r.status_code, r.text[:300].replace(ONTOP_KEY, "***"))
        return link
    except (requests.RequestException, ValueError) as e:
        print("Lỗi Ontop:", type(e).__name__)
        return None


def bumx_link(dest):
    try:
        r = requests.get("https://linkfree.click/s/link/shorten",
                         params={"api": BUMX_KEY, "url": dest}, timeout=15)
        link = r.json().get("shortenedUrl")
        if not link:
            print("Bumx trả về:", r.status_code, r.text[:300].replace(BUMX_KEY, "***"))
        return link
    except (requests.RequestException, ValueError, AttributeError) as e:
        print("Lỗi Bumx:", type(e).__name__)
        return None


def free_key(cat):
    """Lấy 1 key chưa phát từ biến KEYS_PROXY / KEYS_TIPA / KEYS_TROLL."""
    for k in re.split(r"[,\s]+", os.getenv("KEYS_" + cat.upper(), "")):
        if k and not db("SELECT 1 FROM keys WHERE key=?", (k,)):
            return k
    return None


@app.get("/go/<token>")
def go(token):
    row = db("SELECT provider FROM keys WHERE token=? AND key IS NULL AND token_exp>?",
             (token, int(time.time())))
    if not row:
        return page("Link đã hết hạn", "Quay lại bot và gõ /getkey.", status=410)
    db("UPDATE keys SET started=COALESCE(started, ?) WHERE token=?", (int(time.time()), token))
    dest = f"{BASE_URL}/get/{token}"
    if row[0][0] == "ontop":
        url = ontop_link(dest)
        if not url:  # API bị chặn/lỗi: để trình duyệt người dùng mở link nhanh
            url = short_url("ontop", dest)
    else:  # Bumx lỗi thì dự phòng sang Ontop
        url = bumx_link(dest) or ontop_link(dest) or short_url("ontop", dest)
    return redirect(url)


@app.get("/get/<token>")
def get_key(token):
    sql = "SELECT key, token_exp, key_exp, started, cat FROM keys WHERE token=?"
    row = db(sql, (token,))
    if not row:
        return page("Link không đúng", "Quay lại bot và gõ /getkey.", status=404)
    key, token_exp, key_exp, started, cat = row[0]
    now = int(time.time())
    if key is None:
        if token_exp < now:
            return page("Link đã hết hạn", "Gõ /getkey để lấy link mới.", status=410)
        if not started or now - started < MIN_SECONDS:
            return page("Chưa vượt link", "Hãy vượt link đầy đủ rồi thử lại.", status=403)
        new_key = free_key(cat)
        if not new_key:
            return page("Hết key", f"{CATS[cat]} đã hết key, quay lại sau nha.", status=410)
        db("UPDATE keys SET key=?, key_exp=? WHERE token=? AND key IS NULL",
           (new_key, now + KEY_TTL, token))
        key, token_exp, key_exp = db(sql, (token,))[0][:3]
    if key_exp < now:
        return page("Key đã hết hạn", "Gõ /getkey để lấy key mới.", status=410)
    return page(f"Key {CATS[cat]}", "Sao chép và lưu key lại nha.", key)


@app.get("/api/verify")
def verify():
    """Gọi: /api/verify?key=MIZZE-...&cat=proxy"""
    row = db("SELECT key_exp, cat FROM keys WHERE key=?", (request.args.get("key", "").strip(),))
    valid = bool(row) and row[0][0] > time.time() and request.args.get("cat") in (None, row[0][1])
    return {"valid": valid, "expires": row[0][0] if valid else None,
            "cat": row[0][1] if valid else None}


# ---------- Bot Telegram ----------
def send(chat_id, text, buttons=None):
    body = {"chat_id": chat_id, "text": text, "disable_web_page_preview": True}
    if buttons:
        body["reply_markup"] = {"inline_keyboard": [
            [{"text": t, "callback_data": d}] for t, d in buttons]}
    requests.post(f"{API}/sendMessage", json=body, timeout=15)


def handle(msg):
    if msg["chat"]["type"] == "private":
        send(msg["chat"]["id"], "MIZZE xin chào! Chọn mục cần lấy key:",
             [(name, c) for c, name in CATS.items()])


def on_button(q):
    requests.post(f"{API}/answerCallbackQuery", json={"callback_query_id": q["id"]}, timeout=15)
    uid = q["from"]["id"]
    cat, _, provider = q.get("data", "").partition(":")
    if cat not in CATS:
        return
    now = int(time.time())
    row = db("SELECT key, key_exp FROM keys WHERE uid=? AND cat=? AND key_exp>? LIMIT 1",
             (uid, cat, now))
    if row:
        send(uid, f"Key {CATS[cat]} của bạn: {row[0][0]}")
    elif not free_key(cat):
        send(uid, f"{CATS[cat]} đã hết key, quay lại sau nha.")
    elif provider not in PROVIDERS:
        send(uid, "Chọn bên vượt link:",
             [(name, f"{cat}:{p}") for p, name in PROVIDERS.items()])
    else:
        token = secrets.token_urlsafe(16)
        db("DELETE FROM keys WHERE uid=? AND cat=? AND key IS NULL", (uid, cat))
        db("INSERT INTO keys(token, uid, cat, provider, token_exp) VALUES(?,?,?,?,?)",
           (token, uid, cat, provider, now + LINK_TTL))
        send(uid, f"Vượt link này để nhận key (hết hạn sau 10 phút):\n{BASE_URL}/go/{token}")


def run_bot():
    offset = 0
    while True:
        try:
            data = requests.get(f"{API}/getUpdates", timeout=40,
                                params={"offset": offset, "timeout": 30}).json()
            if not data.get("ok"):
                print("Telegram báo lỗi:", data.get("description"))
                time.sleep(5)
                continue
            for update in data["result"]:
                offset = update["update_id"] + 1
                if "message" in update:
                    handle(update["message"])
                elif "callback_query" in update:
                    on_button(update["callback_query"])
        except Exception as e:  # không in chi tiết để tránh lộ token
            print("Bot lỗi:", type(e).__name__)
            time.sleep(5)


if __name__ == "__main__":
    db("""CREATE TABLE IF NOT EXISTS keys(
        token TEXT PRIMARY KEY, uid INTEGER, key TEXT UNIQUE,
        token_exp INTEGER, key_exp INTEGER,
        cat TEXT, provider TEXT, started INTEGER)""")
    threading.Thread(target=run_bot, daemon=True).start()
    print(f"Đang chạy ở cổng {PORT}")
    serve(app, host="0.0.0.0", port=PORT)
