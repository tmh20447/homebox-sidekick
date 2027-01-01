import base64
import json
import logging
import os
import re
import secrets
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from datetime import date

import httpx
from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, Response

from . import ai, config, db, homebox, mail

log = logging.getLogger("sidekick")
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logging.getLogger("httpx").setLevel(logging.WARNING)


@asynccontextmanager
async def lifespan(_):
    start()
    yield


app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
work = ThreadPoolExecutor(2)
HERE = os.path.dirname(__file__)
GAPS = ("price", "photo", "receipt", "manual")
_cache = {"items": [], "at": 0.0}
_cache_lock = threading.Lock()
_mail_lock = threading.Lock()


# ---------- inventory ----------
def slim(e):
    kinds = {a.get("type") for a in e.get("attachments") or []}
    have = {"price": (e.get("purchasePrice") or 0) > 0, "photo": "photo" in kinds,
            "receipt": "receipt" in kinds, "manual": "manual" in kinds}
    d = lambda k: e[k] if homebox.has_date(e.get(k)) else ""
    return {"id": e["id"], "name": e["name"], "quantity": e.get("quantity") or 1,
            "location": (e.get("parent") or e.get("location") or {}).get("name", ""),
            "purchasePrice": e.get("purchasePrice") or 0, "purchaseDate": d("purchaseDate"),
            "purchaseFrom": e.get("purchaseFrom") or "", "manufacturer": e.get("manufacturer") or "",
            "modelNumber": e.get("modelNumber") or "", "serialNumber": e.get("serialNumber") or "",
            "warrantyExpires": d("warrantyExpires"), "lifetimeWarranty": bool(e.get("lifetimeWarranty")),
            "archived": bool(e.get("archived")), "sold": homebox.has_date(e.get("soldDate")),
            "missing": [g for g in GAPS if not have[g]]}


def inventory(fresh=False):
    with _cache_lock:
        if fresh or time.time() - _cache["at"] > 600:
            _cache["items"] = [slim(e) for e in homebox.all_items()]
            _cache["at"] = time.time()
        return _cache["items"]


def stale():
    _cache["at"] = 0.0


STOP = {"the", "and", "with", "for", "black", "white", "inch", "pack", "new", "set", "in", "of", "a"}


def words(s):
    return {w for w in re.findall(r"[a-z0-9]+", s.lower()) if len(w) > 1 and w not in STOP}


def same_purchase(it, x, vendor, day):
    """True when an item was already entered by hand for this very purchase: same store, within a few days, similar name."""
    try:
        gap = abs((date.fromisoformat(x["purchaseDate"][:10]) - date.fromisoformat(day)).days)
    except ValueError:
        return False
    a, b, v = words(it["name"]), words(x["name"]), words(vendor)
    return gap <= 4 and bool(v & words(x["purchaseFrom"])) and len(a & b) / max(1, len(a | b)) >= 0.6


def best_match(it, items, strict=False, vendor="", day=""):
    """An existing item this line probably refers to, or ''. strict is for saving without a person checking:
    the same purchase entered by hand, or the same model or name with no purchase recorded yet."""
    if strict:
        items = [x for x in items if "receipt" in x["missing"]]
        for x in items:
            if same_purchase(it, x, vendor, day):
                return x["id"]
        items = [x for x in items if not x["purchaseDate"]]
    model = it.get("model", "").lower().replace("-", "")
    if len(model) > 3:
        for x in items:
            if x["modelNumber"].lower().replace("-", "") == model:
                return x["id"]
    w, best, score = words(it["name"]), "", 0.0
    for x in items:
        xw = words(x["name"])
        if w and xw:
            s = len(w & xw) / min(len(w), len(xw)) if len(w & xw) > 1 or w == xw else 0
            if strict and w != xw:
                s = 0
            if s > score:
                best, score = x["id"], s
    return best if score >= 0.75 else ""


# ---------- drafts ----------
def draft(did):
    with db.conn() as c:
        r = c.execute("SELECT * FROM drafts WHERE id=?", (did,)).fetchone()
    if not r:
        raise HTTPException(404, "That draft no longer exists.")
    return r


def set_draft(did, **kw):
    with db.conn() as c:
        c.execute(f"UPDATE drafts SET {','.join(k + '=?' for k in kw)} WHERE id=?", (*kw.values(), did))


def new_draft(source, title, data, mime, ext, stem):
    fn = uuid.uuid4().hex + ext
    with open(os.path.join(db.FILES, fn), "wb") as f:
        f.write(data)
    stem = re.sub(r"[^\w .-]+", "", stem).strip(" .")[:80] or "receipt"
    with db.conn() as c:
        return c.execute("INSERT INTO drafts(created,source,title,status,data,file,filename,mime) VALUES(?,?,?,?,?,?,?,?)",
                         (db.now().isoformat(timespec="seconds"), source, title[:200], "processing", "{}",
                          fn, stem + ext, mime)).lastrowid


def file_of(r):
    with open(os.path.join(db.FILES, r["file"]), "rb") as f:
        return f.read()


def drop_file(r):
    try:
        os.remove(os.path.join(db.FILES, r["file"]))
    except OSError:
        pass


def clean_date(s):
    try:
        return date.fromisoformat((s or "")[:10]).isoformat()
    except ValueError:
        return ""


def first_time(d, what):
    """Confirmation, invoice and shipped emails repeat the same purchase. True only the first time it is seen."""
    who = d["order_number"].strip().lower() or f"{d['vendor']}|{d['date']}|{d['total']}".lower()
    with db.conn() as c:
        return bool(c.execute("INSERT OR IGNORE INTO seen_lines VALUES(?)", (f"{who}|{what}",)).rowcount)


PAYERS = re.compile(r"^From:.*@(?:[\w-]+\.)*(?:klarna|affirm|paypal|afterpay|sezzle|link)\.com\b", re.I | re.M)


def twin(did, d, payer):
    """The draft for the same order from the other side: a payment service's email when this one is the store's, or the
    reverse. They must agree on the store, the amount charged and the day, and each email pairs up only once."""
    if d["total"] <= 0:
        return None
    with db.conn() as c:
        rows = c.execute("SELECT * FROM drafts WHERE source='gmail' AND status IN ('done','pending') AND id<>? "
                         "ORDER BY id DESC LIMIT 300", (did,)).fetchall()
    for r in rows:
        o = json.loads(r["data"])
        if o.get("payer") != (not payer) or o.get("paired") or abs(o["total"] - d["total"]) > 0.01:
            continue
        a, b = clean_date(o["date"]), clean_date(d["date"])
        if a and b and abs((date.fromisoformat(a) - date.fromisoformat(b)).days) > 4:
            continue
        if words(o["vendor"]) & words(d["vendor"]) or o["vendor"] == d["vendor"] != "":  # words() knows only a-z names
            return r
    return None


def set_aside(r):
    """The store's receipt is saved, so the copy a payment service's email made is archived. Nothing is deleted."""
    o = json.loads(r["data"])
    if r["status"] == "pending":
        drop_file(r)
        set_draft(r["id"], status="skipped")
        return
    for it in o["items"]:
        if it.get("id") and not it["target"]:  # an entry it created, not one typed in by hand
            with homebox.collection(homebox.collection_id(config.RECEIPTS_COLLECTION) if it.get("receipt") else ""):
                homebox.update(it["id"], {"archived": True})
    set_draft(r["id"], data=json.dumps(o | {"paired": True}))


def read_draft(did, genuine=False):
    """Claude reads the file. Uploads, and emails that shouldn't be trusted blindly, wait for review.
    Returns 'added', 'review', 'skipped' or 'error'."""
    r = draft(did)
    try:
        d = ai.read_receipt(file_of(r), r["mime"], db.kv_get(f"mail:{did}", ""))
        from_mail = r["source"] == "gmail"
        usd = d["currency"].strip().upper() in ("", "USD", "$", "US$")
        auto = from_mail and config.AUTO_ADD and genuine and usd
        around = db.kv_get(f"mail:{did}", "") or (file_of(r).decode("utf-8", "replace") if r["mime"] == "text/plain" else "")
        payer = from_mail and bool(PAYERS.search(around.split("\n\n")[0]))
        if from_mail and not d["is_purchase"]:
            drop_file(r)
            set_draft(did, status="skipped")
            return "skipped"
        try:
            inv = inventory(fresh=auto)
        except RuntimeError:
            if auto:
                raise
            inv = []
        out, rest = [], []
        for it in d["items"]:
            price = round(max(0.0, float(it["unit_price"])), 2)
            if from_mail and not it["keeps"]:
                rest.append((it["name"], price * max(1, it["quantity"] or 1)))
                continue
            if from_mail and (price < config.EMAIL_MIN_PRICE or not first_time(d, " ".join(sorted(words(it["name"]))))):
                continue
            used = [o["target"] for o in out]
            target = best_match(it, [x for x in inv if x["id"] not in used], auto, d["vendor"], clean_date(d["date"]))
            out.append({"name": it["name"][:255], "manufacturer": it["manufacturer"], "modelNumber": it["model"],
                        "serialNumber": it["serial"], "quantity": max(1, round(it["quantity"] or 1)),
                        "purchasePrice": price, "warrantyExpires": clean_date(it["warranty_expires"]),
                        "warrantyDetails": it["warranty_details"], "target": target, "notes": "", "receipt": "",
                        "include": True, "saved": ""})
        # Groceries, services and unnamed orders become one entry per receipt, not dozens of items.
        cost = round(sum(p for _, p in rest) or (0 if d["items"] else max(0.0, d["total"])), 2)
        if from_mail and (rest or not d["items"]) and cost >= config.EMAIL_MIN_PRICE and cost > 0 and first_time(d, "*"):
            out.append({"name": f"{d['vendor'] or 'Store'} purchase {clean_date(d['date'])}".strip()[:255],
                        "manufacturer": "", "modelNumber": "", "serialNumber": "", "quantity": 1,
                        "purchasePrice": cost, "warrantyExpires": "", "warrantyDetails": "", "target": "",
                        "notes": ", ".join(n for n, _ in rest)[:900], "receipt": d["category"].title(), "include": True, "saved": ""})
        if from_mail and not out:
            drop_file(r)
            set_draft(did, status="skipped")
            return "skipped"
        other = twin(did, d, payer) if from_mail else None
        if other and payer:  # the store's own receipt is already saved
            set_draft(other["id"], data=json.dumps(json.loads(other["data"]) | {"paired": True}))
            drop_file(r)
            set_draft(did, status="skipped")
            return "skipped"
        data = {"vendor": d["vendor"], "date": clean_date(d["date"]), "order": d["order_number"],
                "currency": d["currency"], "location": "", "items": out}
        if from_mail:
            data |= {"total": d["total"], "payer": payer}
        auto = auto and all(i["purchasePrice"] > 0 for i in out)
        set_draft(did, status="saving" if auto else "pending", error="", data=json.dumps(data))
        if auto:
            save_draft(did, data, auto=True)
            if other:
                set_aside(other)
                data["paired"] = True
                set_draft(did, data=json.dumps(data))
            set_draft(did, status="done")
            drop_file(r)
            stale()
            return "added"
        return "review"
    except Exception as e:
        log.warning("draft %s: %s", did, e)
        set_draft(did, status="error", error=str(e)[:300])
        return "error"


def save_draft(did, d, auto=False):
    """Writes a draft. Each finished line is recorded, so a retry never makes duplicates."""
    r = draft(did)
    data = file_of(r)
    todo = [it for it in d["items"] if it["include"] and it.get("saved") != "done"]
    receipts = homebox.collection_id(config.RECEIPTS_COLLECTION) if any(it.get("receipt") and not it["target"] for it in todo) else ""
    for it in todo:
        # Groceries, subscriptions and the like go to their own collection, out of the inventory's total value.
        away = receipts if it.get("receipt") and not it["target"] else ""
        with homebox.collection(away):
            save_line(did, d, it, homebox.location_id(it["receipt"]) if away else d["location"], data, r, auto)


def save_line(did, d, it, location, data, r, auto):
    tag = homebox.tag_id("Auto-added") if auto else ""
    eid = it["target"] or it.get("saved")
    fresh = not it["target"]
    if not eid:
        eid = homebox.create(it["name"], location, it["quantity"])
        it["saved"] = eid
        set_draft(did, data=json.dumps(d))
    notes = "\n".join(x for x in (f"Order {d['order']}" if d["order"] else "", it.get("notes", "")) if x)
    homebox.update(eid, {k: it[k] for k in ("manufacturer", "modelNumber", "serialNumber", "purchasePrice",
                                            "warrantyExpires", "warrantyDetails")}
                   | {"purchaseFrom": d["vendor"], "purchaseDate": d["date"], "notes": notes if fresh else ""},
                   overwrite=fresh or it.get("overwrite", False), tag=tag)
    homebox.attach(eid, data, r["filename"], r["mime"], "receipt")
    it["saved"], it["id"] = "done", eid
    set_draft(did, data=json.dumps(d))


OLD_RECEIPT = re.compile(r" purchase( \d{4}-\d\d-\d\d)?$")


GROCERS = re.compile(r"walmart|sam's club|costco|food lion|food city|kroger|aldi|publix|instacart|trader joe|whole foods|"
                     r"ingles|piggly|safeway|target|dollar general|dollar tree", re.I)
RENEWS = re.compile(r"apple|google|netflix|hulu|disney\+|spotify|telephone|wireless|internet|verizon|at&t|t-mobile|"
                    r"comcast|xfinity|meshy|openai|anthropic|github|cloudflare|adobe|canva|microsoft|patreon", re.I)


def category(name):
    """For receipts saved before Claude was asked for a category. Goes by store name, so it costs nothing."""
    return "Groceries" if GROCERS.search(name) else "Subscriptions" if RENEWS.search(name) else "Other"


def move_receipts():
    """Moves receipts saved before the receipts collection existed: copies each one there, then archives the original.
    Nothing is deleted, and archived items don't count toward the total value."""
    cid = homebox.collection_id(config.RECEIPTS_COLLECTION)
    if not cid:
        raise RuntimeError(f"HomeBox has no collection named {config.RECEIPTS_COLLECTION}.")
    with db.conn() as c:
        waiting = c.execute("SELECT * FROM drafts WHERE status='pending' AND source='gmail'").fetchall()
    for r in waiting:
        d = json.loads(r["data"])
        old = [i for i in d["items"] if "receipt" not in i and OLD_RECEIPT.search(i["name"])]
        if old:
            kind = category(old[0]["name"])
            for i in old:
                i["receipt"] = kind
            set_draft(r["id"], data=json.dumps(d))
    moved = 0
    for e in homebox.all_items():
        if e.get("archived") or not OLD_RECEIPT.search(e["name"]) or "Auto-added" not in [t["name"] for t in e.get("tags") or []]:
            continue
        files = [(homebox.download(e["id"], a["id"]), a) for a in e.get("attachments") or []]
        if not files:
            continue
        key = "moved:" + e["id"]
        with homebox.collection(cid):
            new = db.kv_get(key) or homebox.create(e["name"], homebox.location_id(category(e["name"])), e.get("quantity") or 1)
            db.kv_set(key, new)
            homebox.update(new, {k: e.get(k) for k in ("purchasePrice", "purchaseFrom", "purchaseDate", "notes")
                                 if k != "purchaseDate" or homebox.has_date(e.get(k))}, tag=homebox.tag_id("Auto-added"))
            have = len(homebox.get(new).get("attachments") or [])
            for data, a in files[have:]:
                homebox.attach(new, data, a["title"], a["mimeType"], a["type"])
            if len(homebox.get(new).get("attachments") or []) < len(files):
                raise RuntimeError(f"The receipt for {e['name']} didn't copy, so the original was left alone. Run this again.")
        homebox.update(e["id"], {"archived": True})
        moved += 1
    stale()
    return moved


# ---------- phone alerts and schedule ----------
def notify(title, message):
    if not config.HA_WEBHOOK_URL:
        raise RuntimeError("HA_WEBHOOK_URL is not set.")
    try:
        r = httpx.post(config.HA_WEBHOOK_URL, json={"title": title, "message": message}, timeout=20)
    except httpx.HTTPError as e:
        raise RuntimeError(f"Can't reach Home Assistant ({type(e).__name__}).") from e
    if r.status_code >= 400:
        raise RuntimeError(f"Home Assistant returned {r.status_code}.")


def warranty_check():
    """One alert per item each time it crosses a WARRANTY_DAYS mark."""
    today, sent = db.now().date(), 0
    for x in inventory(fresh=True):
        exp = clean_date(x["warrantyExpires"])
        if not exp or x["lifetimeWarranty"] or x["archived"] or x["sold"]:
            continue
        left = (date.fromisoformat(exp) - today).days
        marks = [m for m in config.WARRANTY_DAYS if left <= m]
        if left < 0 or not marks:
            continue
        key = f"{x['id']}|{exp}|{marks[0]}"
        with db.conn() as c:
            if c.execute("SELECT 1 FROM alerts WHERE k=?", (key,)).fetchone():
                continue
        when = "today" if left == 0 else "tomorrow" if left == 1 else f"in {left} days"
        notify("Warranty ending", f"{x['name']}: warranty ends {when} ({exp}).")
        with db.conn() as c:
            c.execute("INSERT INTO alerts VALUES(?,?)", (key, db.now().isoformat()))
        sent += 1
    return sent


def mail_check():
    if not config.GMAIL:
        raise RuntimeError("No Gmail address and app password are set.")
    if not config.ANTHROPIC_API_KEY:
        raise RuntimeError("ANTHROPIC_API_KEY is not set.")
    if not _mail_lock.acquire(blocking=False):
        raise RuntimeError("Gmail is already being checked.")
    added, review, problems = [], 0, []
    try:
        for user, password in config.GMAIL:
            try:
                review += check_box(user, password, added)
            except Exception as e:
                problems.append(f"{user}: {str(e)[:150]}")
        if (added or review) and config.HA_WEBHOOK_URL:
            text = []
            if added:
                names = ", ".join(added[:4]) + (f" and {len(added) - 4} more" if len(added) > 4 else "")
                text.append(f"Added {names}.")
            if review:
                text.append(f"{review} to review.")
            try:
                notify("HomeBox", " ".join(text))
            except RuntimeError as e:
                problems.append(str(e))
        if problems:
            raise RuntimeError(" | ".join(problems))
        return len(added) + review
    finally:
        _mail_lock.release()


def check_box(user, password, added):
    review = 0
    with db.conn() as c:
        seen = {r[0] for r in c.execute("SELECT message_id FROM seen_mail")}
    for mid, m in mail.fetch(user, password, config.GMAIL_QUERY, seen):
        if db.ai_left() <= 0:
            raise RuntimeError("daily AI limit reached, the rest will be read tomorrow.")
        data, mime, ext = (m["pdf"], "application/pdf", ".pdf") if m["pdf"] else (m["text"].encode(), "text/plain", ".txt")
        did = new_draft("gmail", m["subject"], data, mime, ext, m["subject"])
        if m["pdf"]:  # the email around a PDF says whether it is a purchase, a refund or a reminder
            db.kv_set(f"mail:{did}", m["text"][:20000])
        result = read_draft(did, m["genuine"])
        r = draft(did)
        if result == "error" and r["data"] == "{}":  # never read: likely a key or network problem, so try again later
            tries = db.kv_get("tries:" + mid, 0) + 1
            db.kv_set("tries:" + mid, tries)
            if tries < 3:
                drop_file(r)
                with db.conn() as c:
                    c.execute("DELETE FROM drafts WHERE id=?", (did,))
                raise RuntimeError(r["error"])
        with db.conn() as c:
            c.execute("INSERT OR IGNORE INTO seen_mail VALUES(?,?)", (mid, db.now().isoformat()))
        if result == "added":
            added += [i["name"] for i in json.loads(r["data"])["items"]]
        review += result in ("review", "error")
    return review


def run_job(name, fn):
    try:
        n, err = fn(), ""
    except Exception as e:
        n, err = 0, str(e)[:300]
        log.warning("%s: %s", name, err)
    db.kv_set("job:" + name, {"at": db.now().isoformat(timespec="seconds"), "count": n, "error": err})
    return {"count": n, "error": err}


def scheduler():
    next_mail = time.time() + 30
    while True:
        try:
            if config.GMAIL and time.time() >= next_mail:
                next_mail = time.time() + config.GMAIL_CHECK_MINUTES * 60
                run_job("gmail", mail_check)
            today = db.now().date().isoformat()
            if config.HA_WEBHOOK_URL and db.now().hour >= config.ALERT_HOUR and db.kv_get("warranty_ok") != today:
                if time.time() - db.kv_get("warranty_try", 0) > 1800:
                    db.kv_set("warranty_try", time.time())
                    if not run_job("warranty", warranty_check)["error"]:
                        db.kv_set("warranty_ok", today)
        except Exception:
            log.exception("scheduler")
        time.sleep(30)


def start():
    db.init()
    if not config.APP_PASSWORD:
        log.warning("APP_PASSWORD is empty: anyone who can open this page can change your HomeBox inventory.")
    if os.environ.get("NO_SCHEDULER") != "1":
        threading.Thread(target=scheduler, daemon=True).start()


# ---------- web ----------
@app.middleware("http")
async def guard(request: Request, nxt):
    if request.url.path != "/health":
        if config.APP_PASSWORD:
            try:
                pw = base64.b64decode(request.headers.get("authorization", "")[6:]).decode().split(":", 1)[1]
            except Exception:
                pw = ""
            if not secrets.compare_digest(pw.encode(), config.APP_PASSWORD.encode()):
                return Response("Password needed", 401, {"WWW-Authenticate": 'Basic realm="HomeBox Sidekick"'})
        # Other websites can't add this header, so they can't drive the app from your browser.
        if request.method != "GET" and request.headers.get("x-sidekick") != "1":
            return JSONResponse({"detail": "Blocked"}, 403)
    r = await nxt(request)
    r.headers["Content-Security-Policy"] = ("default-src 'self'; style-src 'self' 'unsafe-inline'; "
                                            "script-src 'self'; img-src 'self' blob:; frame-ancestors 'self'")
    r.headers["X-Content-Type-Options"] = "nosniff"
    r.headers["Cache-Control"] = "no-store"
    return r


@app.exception_handler(RuntimeError)
@app.exception_handler(ValueError)
def oops(_, e):
    return JSONResponse({"detail": str(e)}, 400)


@app.get("/health")
def health():
    return {"ok": True}


@app.get("/")
def index():
    return FileResponse(os.path.join(HERE, "index.html"))


@app.get("/app.js")
def js():
    return FileResponse(os.path.join(HERE, "app.js"), media_type="text/javascript")


async def upload_bytes(f):
    data = await f.read(config.MAX_UPLOAD + 1)
    if len(data) > config.MAX_UPLOAD:
        raise HTTPException(413, "That file is over 20 MB.")
    return data


@app.post("/api/receipts")
async def add_receipt(file: UploadFile = File(...)):
    raw = await upload_bytes(file)
    data, mime, ext = ai.prepare(raw, file.content_type if file.content_type != "text/plain" else "")
    did = new_draft("photo", file.filename or "Receipt", data, mime, ext, f"Receipt {db.now():%Y-%m-%d}")
    work.submit(read_draft, did)
    return {"id": did}


@app.get("/api/drafts")
def drafts():
    with db.conn() as c:
        rows = c.execute("SELECT * FROM drafts WHERE status IN ('processing','pending','saving','error') ORDER BY id DESC")
        return [{"id": r["id"], "created": r["created"], "source": r["source"], "title": r["title"], "mime": r["mime"],
                 "status": r["status"], "error": r["error"], "data": json.loads(r["data"])} for r in rows]


@app.get("/api/recent")
def recent():
    with db.conn() as c:
        rows = c.execute("SELECT * FROM drafts WHERE status='done' AND source='gmail' ORDER BY id DESC LIMIT 15").fetchall()
    out = []
    for r in rows:
        d = json.loads(r["data"])
        out += [{"id": i["id"], "name": i["name"], "price": i["purchasePrice"], "vendor": d["vendor"], "date": d["date"], "receipt": i.get("receipt", "")}
                for i in d["items"] if i.get("id")]
    return out


@app.get("/api/drafts/{did}/file")
def draft_file(did: int):
    r = draft(did)
    return FileResponse(os.path.join(db.FILES, r["file"]), media_type=r["mime"],
                        headers={"Content-Disposition": "inline"})


@app.post("/api/drafts/{did}/retry")
def retry(did: int):
    with db.conn() as c:
        ok = c.execute("UPDATE drafts SET status='processing', error='' WHERE id=? AND status='error' AND data='{}'",
                       (did,)).rowcount
        if not ok:  # it was read fine and failed while saving, so go back to review
            c.execute("UPDATE drafts SET status='pending', error='' WHERE id=? AND status='error'", (did,))
    if ok:
        work.submit(read_draft, did)
    return {"ok": True}


@app.post("/api/drafts/{did}/dismiss")
def dismiss(did: int):
    r = draft(did)
    with db.conn() as c:
        if c.execute("UPDATE drafts SET status='dismissed' WHERE id=? AND status IN ('pending','error')", (did,)).rowcount:
            drop_file(r)
    return {"ok": True}


@app.post("/api/drafts/{did}/save")
async def save(did: int, request: Request):
    body = await request.json()
    from starlette.concurrency import run_in_threadpool
    return await run_in_threadpool(_save, did, body)


def _save(did, body):
    old = json.loads(draft(did)["data"])
    if len(body["items"]) != len(old.get("items", [])):
        raise ValueError("This draft changed. Reload the page.")
    d = {"vendor": str(body["vendor"]).strip(), "date": clean_date(body["date"]), "order": old["order"],
         "currency": old["currency"], "location": str(body.get("location") or ""), "items": []}
    for it, o in zip(body["items"], old["items"]):
        n = {k: str(it.get(k) or "").strip() for k in ("name", "manufacturer", "modelNumber", "serialNumber",
                                                       "warrantyDetails", "target")} | {"notes": o.get("notes", ""), "receipt": o.get("receipt", "")}
        n["quantity"] = max(1, int(float(it.get("quantity") or 1)))
        n["purchasePrice"] = round(max(0.0, float(it.get("purchasePrice") or 0)), 2)
        n["warrantyExpires"] = clean_date(it.get("warrantyExpires"))
        n["include"], n["overwrite"], n["saved"] = bool(it.get("include")), bool(it.get("overwrite")), o["saved"]
        if n["include"] and not n["name"]:
            raise ValueError("Every item needs a name.")
        d["items"].append(n)
    if not any(i["include"] for i in d["items"]):
        raise ValueError("Pick at least one item to save.")
    with db.conn() as c:
        if not c.execute("UPDATE drafts SET status='saving', data=? WHERE id=? AND status='pending'",
                         (json.dumps(d), did)).rowcount:
            raise ValueError("This draft was already saved or is being saved.")
    try:
        save_draft(did, d)
    except Exception as e:
        log.warning("save %s: %s", did, e)
        set_draft(did, status="error", error=str(e)[:300])
        raise RuntimeError(str(e)) from e
    set_draft(did, status="done")
    drop_file(draft(did))
    stale()
    return {"saved": sum(i["include"] for i in d["items"])}


@app.get("/api/items")
def items(fresh: bool = False):
    inv = inventory(fresh)
    with db.conn() as c:
        skips = {(r["item"], r["gap"]) for r in c.execute("SELECT * FROM skips")}
    return [x | {"missing": [g for g in x["missing"] if (x["id"], g) not in skips]}
            for x in inv if not x["archived"] and not x["sold"]]


@app.get("/api/locations")
def locs():
    return homebox.locations()


@app.post("/api/items/{eid}/skip")
def skip(eid: uuid.UUID, gap: str = Form(...)):
    if gap not in GAPS:
        raise ValueError("Unknown gap.")
    with db.conn() as c:
        c.execute("INSERT OR IGNORE INTO skips VALUES(?,?)", (str(eid), gap))
    return {"ok": True}


@app.post("/api/items/{eid}/fields")
def fields(eid: uuid.UUID, purchasePrice: float = Form(0), purchaseDate: str = Form(""), purchaseFrom: str = Form(""),
           manufacturer: str = Form(""), modelNumber: str = Form(""), serialNumber: str = Form(""),
           warrantyExpires: str = Form("")):
    ch = homebox.update(str(eid), {"purchasePrice": max(0.0, purchasePrice), "purchaseDate": clean_date(purchaseDate),
                                   "purchaseFrom": purchaseFrom.strip(), "manufacturer": manufacturer.strip(),
                                   "modelNumber": modelNumber.strip(), "serialNumber": serialNumber.strip(),
                                   "warrantyExpires": clean_date(warrantyExpires)}, overwrite=True)
    stale()
    return {"changed": ch}


@app.post("/api/items/{eid}/attach")
async def attach(eid: uuid.UUID, kind: str = Form(...), file: UploadFile = File(...)):
    if kind not in ("photo", "receipt", "manual", "warranty"):
        raise ValueError("Unknown file type.")
    data, mime, ext = ai.prepare(await upload_bytes(file), "")
    if kind == "photo" and mime != "image/jpeg":
        raise ValueError("A photo has to be an image, not a PDF.")
    from starlette.concurrency import run_in_threadpool
    await run_in_threadpool(homebox.attach, str(eid), data, f"{kind.title()} {db.now():%Y-%m-%d}{ext}", mime, kind,
                            kind == "photo")
    stale()
    return {"ok": True}


@app.post("/api/read-label")
async def read_label(file: UploadFile = File(...)):
    data, mime, _ = ai.prepare(await upload_bytes(file), "")
    from starlette.concurrency import run_in_threadpool
    d = await run_in_threadpool(ai.read_label, data, mime)
    return {"manufacturer": d["manufacturer"], "modelNumber": d["model"], "serialNumber": d["serial"],
            "purchasePrice": d["price"], "purchaseFrom": d["vendor"], "purchaseDate": clean_date(d["date"]),
            "warrantyExpires": clean_date(d["warranty_expires"])}


@app.get("/api/status")
def status():
    try:
        who = homebox.call("GET", "/users/self").json()
        receipts = config.RECEIPTS_COLLECTION if homebox.collection_id(config.RECEIPTS_COLLECTION) else ""
        hb = {"ok": True, "text": f"Connected as {(who.get('item') or who).get('name', '')}"}
    except RuntimeError as e:
        hb, receipts = {"ok": False, "text": str(e)}, ""
    return {"homebox": hb, "receipts": receipts, "homebox_url": config.HOMEBOX_PUBLIC_URL, "password": bool(config.APP_PASSWORD),
            "claude": bool(config.ANTHROPIC_API_KEY), "model": config.CLAUDE_MODEL,
            "ai_used": int(db.kv_get("ai:" + db.now().date().isoformat(), 0)), "ai_limit": config.MAX_AI_CALLS_PER_DAY,
            "gmail": [u for u, _ in config.GMAIL], "auto": config.AUTO_ADD, "gmail_query": config.GMAIL_QUERY,
            "gmail_minutes": config.GMAIL_CHECK_MINUTES, "min_price": config.EMAIL_MIN_PRICE,
            "alerts": bool(config.HA_WEBHOOK_URL), "warranty_days": config.WARRANTY_DAYS, "alert_hour": config.ALERT_HOUR,
            "jobs": {n: db.kv_get("job:" + n) for n in ("gmail", "warranty", "move")}}


@app.post("/api/run/{job}")
def run(job: str):
    if job == "test-alert":
        notify("HomeBox Sidekick", "Test alert. Warranty reminders will look like this.")
        return {"count": 1, "error": ""}
    if job == "move":
        work.submit(run_job, "move", move_receipts)
        return {"count": 0, "error": ""}
    if job not in ("gmail", "warranty"):
        raise HTTPException(404)
    return run_job(job, mail_check if job == "gmail" else warranty_check)
