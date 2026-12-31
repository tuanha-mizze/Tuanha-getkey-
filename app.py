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


DATABASE_URL = (os.getenv("DATABASE_URL") or "").strip()
PG, PG_LOCK = None, threading.Lock()


def pg(sql, args):
    """Chạy lệnh trên Postgres (Neon), mất kết nối thì nối lại 1 lần."""
    global PG
    import psycopg
    if sql.startswith("INSERT OR IGNORE"):
        sql = sql.replace("INSERT OR IGNORE", "INSERT") + " ON CONFLICT DO NOTHING"
    elif sql.startswith("INSERT OR REPLACE INTO prices"):
        sql = sql.replace("OR REPLACE ", "") + " ON CONFLICT (days) DO UPDATE SET price=EXCLUDED.price"
    sql = sql.replace("?", "%s")
    with PG_LOCK:
        for last in (False, True):
            try:
                if PG is None or PG.closed:
                    PG = psycopg.connect(DATABASE_URL, autocommit=True, connect_timeout=15,
                                         prepare_threshold=None)
                cur = PG.execute(sql, args)
                return cur.fetchall() if cur.description else []
            except psycopg.OperationalError:
                PG = None
                if last:
                    raise


def db(sql, args=()):
    if DATABASE_URL:
        return pg(sql, args)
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


def key_secs(key):
    row = db("SELECT secs FROM stock WHERE key=?", (key,))
    return row[0][0] if row else KEY_TTL


def free_key(cat):
    """Lấy 1 key chưa phát từ biến KEYS_PROXY / KEYS_TIPA / KEYS_TROLL."""
    added = [r[0] for r in db("SELECT key FROM stock WHERE cat=?", (cat,))]
    for k in added + re.split(r"[,\s]+", os.getenv("KEYS_" + cat.upper(), "")):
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
        uid, provider = db("SELECT uid, provider FROM keys WHERE token=?", (token,))[0]
        if used_count(uid, provider) >= MAX_KEYS:
            return page("Hết lượt", "Cậu đã lấy đủ key hôm nay.", status=403)
        new_key = free_key(cat)
        if not new_key:
            return page("Hết key", f"{CATS[cat]} đã hết key, quay lại sau nha.", status=410)
        db("UPDATE keys SET key=?, key_exp=? WHERE token=? AND key IS NULL",
           (new_key, now + key_secs(new_key), token))
        key, token_exp, key_exp = db(sql, (token,))[0][:3]
    if key_exp < now:
        return page("Key đã hết hạn", "Gõ /getkey để lấy key mới.", status=410)
    return page(f"Key {CATS[cat]}", f"Dùng được đến {fmt(key_exp)}.", key)


@app.get("/api/verify")
def verify():
    """Gọi: /api/verify?key=MIZZE-...&cat=proxy"""
    row = db("SELECT key_exp, cat FROM keys WHERE key=?", (request.args.get("key", "").strip(),))
    valid = bool(row) and row[0][0] > time.time() and request.args.get("cat") in (None, row[0][1])
    return {"valid": valid, "expires": row[0][0] if valid else None,
            "cat": row[0][1] if valid else None}


# ---------- Bot Telegram ----------
def btn(text, data=None, url=None, style=None):
    b = {"text": text}
    b.update({"url": url} if url else {"callback_data": data})
    if style:  # primary = xanh dương, success = xanh lá, danger = đỏ
        b["style"] = style
    return b


def send(chat_id, text, rows=None):
    body = {"chat_id": chat_id, "text": text, "disable_web_page_preview": True}
    if rows:
        body["reply_markup"] = {"inline_keyboard": rows}
    requests.post(f"{API}/sendMessage", json=body, timeout=15)


HELP = """Lệnh admin:
/them proxy 7d key1 key2 - nạp key có hạn (h = giờ, d = ngày)
/kho - xem kho và thống kê
/conhan - xem danh sách key còn hạn
/xoa KEY - khóa và xóa 1 key
/tat tên - tắt proxy, tipa, troll, ontop, bumx
/bat tên - bật lại
/tb nội dung - gửi thông báo cho mọi người
/themadmin ID - thêm admin (chỉ chủ bot)
/xoaadmin ID - gỡ admin (chỉ chủ bot)
/gia 7 80000 - sửa giá gói 1, 7 hoặc 30 ngày"""


def is_owner(uid):
    return str(uid) == os.getenv("ADMIN_ID", "").strip()


def is_admin(uid):
    return is_owner(uid) or bool(db("SELECT 1 FROM admins WHERE uid=?", (uid,)))


def is_off(name):
    return bool(db("SELECT 1 FROM off WHERE name=?", (name,)))


def stock_left(cat):
    env = re.split(r"[,\s]+", os.getenv("KEYS_" + cat.upper(), ""))
    added = [r[0] for r in db("SELECT key FROM stock WHERE cat=?", (cat,))]
    used = {r[0] for r in db("SELECT key FROM keys WHERE key IS NOT NULL")}
    return len({k for k in env + added if k} - used)


def admin(chat_id, text):
    cmd, *args = text.split()
    if cmd == "/them":
        m = re.fullmatch(r"(\d+)([hd])", args[1].lower()) if len(args) > 2 else None
        if not m or args[0] not in CATS or not int(m[1]):
            send(chat_id, "Cách dùng: /them proxy 7d key1 key2 (12h = 12 giờ, 7d = 7 ngày)")
            return
        secs = int(m[1]) * (3600 if m[2] == "h" else 86400)
        for k in args[2:]:
            db("INSERT OR IGNORE INTO stock(key, cat, secs) VALUES(?,?,?)", (k.strip(","), args[0], secs))
        send(chat_id, f"Đã nạp key hạn {m[1]} {'giờ' if m[2] == 'h' else 'ngày'}. "
                      f"{CATS[args[0]]} còn {stock_left(args[0])} key.")
    elif cmd in ("/themadmin", "/xoaadmin"):
        if not is_owner(chat_id):
            send(chat_id, "Chỉ chủ bot dùng được lệnh này.")
        elif not args or not args[0].isdigit():
            send(chat_id, f"Cách dùng: {cmd} ID (người đó gõ /id để lấy)")
        elif cmd == "/themadmin":
            db("INSERT OR IGNORE INTO admins(uid) VALUES(?)", (int(args[0]),))
            send(chat_id, f"Đã thêm admin {args[0]}.")
        else:
            db("DELETE FROM admins WHERE uid=?", (int(args[0]),))
            send(chat_id, f"Đã gỡ admin {args[0]}.")
    elif cmd == "/gia":
        if len(args) == 2 and args[0] in ("1", "7", "30") and args[1].isdigit():
            db("INSERT OR REPLACE INTO prices(days, price) VALUES(?,?)", (int(args[0]), int(args[1])))
            send(chat_id, f"Gói {PLANS[int(args[0])][0]}: {money(int(args[1]))}")
        else:
            send(chat_id, "Cách dùng: /gia 7 80000 (gói 1, 7 hoặc 30)")
    elif cmd == "/conhan":
        now = int(time.time())
        lines = []
        for c, name in CATS.items():
            used = {r[0] for r in db("SELECT key FROM keys WHERE key IS NOT NULL")}
            env = re.split(r"[,\s]+", os.getenv("KEYS_" + c.upper(), ""))
            added = [r[0] for r in db("SELECT key FROM stock WHERE cat=?", (c,))]
            free = [k for k in dict.fromkeys(added + env) if k and k not in used]
            lines.append(f"📂 {name}")
            lines.append(f"Chưa phát ({len(free)}):")
            lines += free
            live = db("SELECT key, key_exp, uid FROM keys WHERE cat=? AND key_exp>? ORDER BY key_exp",
                      (c, now))
            lines.append(f"Đã phát, còn hạn ({len(live)}):")
            lines += [f"{k} | đến {fmt(e)} | ID {u}" for k, e, u in live]
            lines.append("")
        part = ""
        for line in lines:  # Telegram giới hạn độ dài mỗi tin
            if len(part) + len(line) > 3500:
                send(chat_id, part)
                part = ""
            part += line + "\n"
        send(chat_id, part)
    elif cmd == "/kho":
        lines = []
        for c, name in CATS.items():
            used = db("SELECT COUNT(*) FROM keys WHERE cat=? AND key IS NOT NULL", (c,))[0][0]
            lines.append(f"{name}: còn {stock_left(c)}, đã phát {used}")
        for p, name in PROVIDERS.items():
            n = db("SELECT COUNT(*) FROM keys WHERE provider=? AND key IS NOT NULL", (p,))[0][0]
            lines.append(f"Vượt qua {name}: {n}")
        off = [r[0] for r in db("SELECT name FROM off")]
        lines.append("Đang tắt: " + (", ".join(off) or "không có"))
        send(chat_id, "\n".join(lines))
    elif cmd == "/xoa" and args:
        db("DELETE FROM stock WHERE key=?", (args[0],))
        # giữ dòng với hạn = 0 để key này không bị phát lại
        db("INSERT OR IGNORE INTO keys(token, key) VALUES(?,?)", (secrets.token_urlsafe(16), args[0]))
        db("UPDATE keys SET key_exp=0 WHERE key=?", (args[0],))
        send(chat_id, "Đã khóa key.")
    elif cmd in ("/tat", "/bat") and args and args[0] in {**CATS, **PROVIDERS}:
        if cmd == "/tat":
            db("INSERT OR IGNORE INTO off(name) VALUES(?)", (args[0],))
        else:
            db("DELETE FROM off WHERE name=?", (args[0],))
        send(chat_id, f"Đã {'tắt' if cmd == '/tat' else 'bật'} {args[0]}.")
    elif cmd == "/tb" and args:
        body = text.split(maxsplit=1)[1]
        users = db("SELECT uid FROM users")
        for (u,) in users:
            send(u, body)
            time.sleep(0.05)
        send(chat_id, f"Đã gửi cho {len(users)} người.")
    else:
        send(chat_id, HELP)


SUPPORT = "https://t.me/tuanhadz"
MAX_KEYS = 2  # số key tối đa mỗi người, mỗi bên vượt link, trong 24 giờ
ICONS = {"proxy": "🛰", "tipa": "📦", "troll": "😈"}
PLANS = {1: ("1 ngày", 15000), 7: ("7 ngày", 80000), 30: ("1 tháng", 150000)}


def price(days):
    row = db("SELECT price FROM prices WHERE days=?", (days,))
    return row[0][0] if row else PLANS[days][1]


def money(n):
    return f"{n:,}đ".replace(",", ".")


def used_count(uid, provider):
    return db("SELECT COUNT(*) FROM keys WHERE uid=? AND provider=? AND key IS NOT NULL AND token_exp>?",
              (uid, provider, int(time.time()) - 86400))[0][0]


def back():
    return [btn("⬅️ Menu chính", "menu")]


def parse_groups(raw):
    """CHANNEL = @nhom1,@nhom2,@nhom3 ; nhóm riêng tư: -100xxxx|https://t.me/+linkmoi"""
    out = []
    for item in re.split(r"[,\s]+", raw):
        if not item:
            continue
        chat, _, link = item.partition("|")
        if not chat.startswith("-"):
            name = chat.replace("https://t.me/", "").lstrip("@").strip("/")
            chat, link = "@" + name, link or f"https://t.me/{name}"
        out.append((chat, link))
    return out


GROUPS = parse_groups(os.getenv("CHANNEL", ""))


def in_group(chat, uid):
    try:
        r = requests.get(f"{API}/getChatMember", timeout=15,
                         params={"chat_id": chat, "user_id": uid}).json()
        if not r.get("ok"):  # sai tên nhóm hoặc bot chưa làm admin
            print("Lỗi kiểm tra nhóm", chat, r.get("description"))
            return False
        m = r["result"]
        return m["status"] in ("creator", "administrator", "member") or bool(m.get("is_member"))
    except requests.RequestException as e:
        print("Lỗi kiểm tra nhóm", chat, type(e).__name__)
        return False


def joined(uid):
    return all(in_group(chat, uid) for chat, _ in GROUPS)


def ask_join(uid, text="📢 Cậu tham gia đủ các nhóm bên dưới, rồi bấm Xác nhận nha."):
    rows = [[btn(f"📢 Tham gia nhóm {i}", url=link, style="primary")]
            for i, (chat, link) in enumerate(GROUPS, 1) if link and not in_group(chat, uid)]
    send(uid, text, rows + [[btn("✅ Xác nhận", "check", style="success")]])


def menu(uid):
    if not joined(uid):
        ask_join(uid)
        return
    rows = [[btn(f"{ICONS[c]} Lấy key {name}", c, style="primary")] for c, name in CATS.items()]
    rows.append([btn("🔑 Key đã vượt", "mine", style="success"), btn("💎 Mua key", "buy", style="success")])
    rows.append([btn("🆘 Báo lỗi", url=SUPPORT, style="danger")])
    send(uid, "✨ MIZZE xin chào! Cậu muốn làm gì?", rows)


def handle(msg):
    if msg["chat"]["type"] == "private":
        uid, text = msg["from"]["id"], msg.get("text", "")
        db("INSERT OR IGNORE INTO users(uid) VALUES(?)", (uid,))
        words = text.split()
        if words and words[0] == "/id":
            send(uid, f"ID của bạn: {uid}")
            return
        if words and words[0] in ("/admin", "/them", "/kho", "/xoa", "/tat", "/bat", "/tb", "/themadmin", "/xoaadmin", "/gia", "/conhan"):
            if is_admin(uid):
                admin(uid, text)
                return
        menu(uid)


def on_button(q):
    requests.post(f"{API}/answerCallbackQuery", json={"callback_query_id": q["id"]}, timeout=15)
    uid = q["from"]["id"]
    db("INSERT OR IGNORE INTO users(uid) VALUES(?)", (uid,))
    parts = q.get("data", "").split(":")
    head = parts[0]
    if not joined(uid):
        ask_join(uid, "❌ Cậu còn thiếu nhóm. Vào đủ rồi bấm Xác nhận lại nha."
                 if head == "check" else "📢 Cậu tham gia đủ các nhóm trước, rồi bấm Xác nhận nha.")
        return
    if head in ("menu", "check"):
        menu(uid)
    elif head == "mine":
        rows = db("SELECT cat, key, key_exp FROM keys WHERE uid=? AND key_exp>?",
                  (uid, int(time.time())))
        text = "\n\n".join(f"{CATS[c]} (hạn {fmt(e)}):\n{k}" for c, k, e in rows)
        send(uid, "🔑 Key còn hạn của cậu:\n\n" + text if rows else "Cậu chưa vượt key nào.",
             [back()])
    elif head == "buy" and len(parts) == 1:
        send(uid, "💎 Cậu muốn mua bản nào?",
             [[btn(f"{ICONS[c]} {name}", f"buy:{c}", style="primary")] for c, name in CATS.items()] + [back()])
    elif head == "buy" and parts[1] in CATS:
        rows = [[btn(f"{label} - {money(price(d))}", f"order:{parts[1]}:{d}", style="success")]
                for d, (label, _) in PLANS.items()]
        send(uid, f"Bảng giá {CATS[parts[1]]}:", rows + [back()])
    elif head == "order" and len(parts) == 3 and parts[1] in CATS:
        label, _ = PLANS[int(parts[2])]
        send(uid, f"Đơn của cậu: {CATS[parts[1]]} - {label} - {money(price(int(parts[2])))}\n"
                  f"ID: {uid}\nBấm nút dưới, gửi tin này cho admin để mua.",
             [[btn("💬 Nhắn admin @tuanhadz", url=SUPPORT, style="primary")], back()])
    elif head in CATS:
        provider = parts[1] if len(parts) > 1 else ""
        if is_off(head) or is_off(provider):
            send(uid, "Mục này đang bảo trì, quay lại sau nha.", [back()])
        elif not free_key(head):
            send(uid, f"{CATS[head]} đã hết key, quay lại sau nha.", [back()])
        elif provider not in PROVIDERS:
            send(uid, "Chọn bên vượt link:",
                 [[btn(f"🔗 {name} ({used_count(uid, p)}/{MAX_KEYS})", f"{head}:{p}", style="primary")
                   for p, name in PROVIDERS.items()], back()])
        elif used_count(uid, provider) >= MAX_KEYS:
            send(uid, f"Cậu đã lấy đủ {MAX_KEYS} key qua {PROVIDERS[provider]}, mai quay lại nha.", [back()])
        else:
            token = secrets.token_urlsafe(16)
            db("DELETE FROM keys WHERE uid=? AND cat=? AND key IS NULL", (uid, head))
            db("INSERT INTO keys(token, uid, cat, provider, token_exp) VALUES(?,?,?,?,?)",
               (token, uid, head, provider, int(time.time()) + LINK_TTL))
            send(uid, "Vượt link để nhận key (hết hạn sau 10 phút):",
                 [[btn("🚀 Vượt link ngay", url=f"{BASE_URL}/go/{token}", style="success")],
                  [btn("🆘 Báo lỗi", url=SUPPORT, style="danger")], back()])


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
        token TEXT PRIMARY KEY, uid BIGINT, key TEXT UNIQUE,
        token_exp BIGINT, key_exp BIGINT,
        cat TEXT, provider TEXT, started BIGINT)""")
    db("CREATE TABLE IF NOT EXISTS stock(key TEXT PRIMARY KEY, cat TEXT, secs BIGINT)")
    db("CREATE TABLE IF NOT EXISTS off(name TEXT PRIMARY KEY)")
    db("CREATE TABLE IF NOT EXISTS users(uid BIGINT PRIMARY KEY)")
    db("CREATE TABLE IF NOT EXISTS admins(uid BIGINT PRIMARY KEY)")
    db("CREATE TABLE IF NOT EXISTS prices(days BIGINT PRIMARY KEY, price BIGINT)")
    print("Lưu dữ liệu:", "database ngoài" if DATABASE_URL else "file tạm (sẽ mất khi khởi động lại)")
    threading.Thread(target=run_bot, daemon=True).start()
    print(f"Đang chạy ở cổng {PORT}")
    serve(app, host="0.0.0.0", port=PORT)
