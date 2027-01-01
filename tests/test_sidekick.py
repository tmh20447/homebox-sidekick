"""Runs against a real, disposable HomeBox: HOMEBOX_URL and HOMEBOX_API_KEY must point at one."""
import io, json, os, sys, tempfile, threading, time
from datetime import timedelta
from http.server import BaseHTTPRequestHandler, HTTPServer

STUB = {"claude": [], "hooks": [], "reply": None, "code": 200, "hook_code": 200}


class H(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["content-length"])))
        if self.path == "/v1/messages":
            STUB["claude"].append((dict(self.headers), body)); code = STUB["code"]
            out = {"stop_reason": "end_turn", "content": [{"type": "text", "text": json.dumps(STUB["reply"])}]} if code == 200 else {"error": {"message": "bad key"}}
        else:
            STUB["hooks"].append(body); out, code = {}, STUB["hook_code"]
        b = json.dumps(out).encode(); self.send_response(code); self.send_header("content-length", str(len(b))); self.end_headers(); self.wfile.write(b)


srv = HTTPServer(("127.0.0.1", 0), H); threading.Thread(target=srv.serve_forever, daemon=True).start()
base = f"http://127.0.0.1:{srv.server_port}"
os.environ.update(DATA_DIR=tempfile.mkdtemp(), ANTHROPIC_URL=base, ANTHROPIC_API_KEY="k", HA_WEBHOOK_URL=base + "/hook",
                  APP_PASSWORD="pw", NO_SCHEDULER="1", GMAIL_USER="me", GMAIL_APP_PASSWORD="a b", GMAIL_USER_2="her", GMAIL_APP_PASSWORD_2="c d", TZ="America/New_York")
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
import pytest
from fastapi.testclient import TestClient
from PIL import Image
from app import ai, config, db, homebox, mail, main

HD = {"x-sidekick": "1"}


@pytest.fixture(scope="session")
def c():
    with TestClient(main.app) as t:
        t.auth = ("x", "pw"); yield t


@pytest.fixture(autouse=True)
def reset():
    STUB.update(claude=[], hooks=[], code=200, hook_code=200)


def png(size=(300, 200)):
    b = io.BytesIO(); Image.new("RGB", size, "white").save(b, "PNG"); return b.getvalue()


def line(name, price, **k):
    return dict(name=name, keeps=True, manufacturer="", model="", serial="", quantity=1, unit_price=price, warranty_expires="", warranty_details="") | k


def receipt(*items, **k):
    return dict(is_purchase=True, total=0, vendor="Best Buy", date="2026-12-20", order_number="A1", currency="USD", category="other", items=list(items)) | k


def wait(c, did):
    for _ in range(100):
        d = next((d for d in c.get("/api/drafts").json() if d["id"] == did), None)
        if d and d["status"] != "processing": return d
        time.sleep(.1)
    raise AssertionError("still processing")


def upload(c, reply):
    STUB["reply"] = reply
    r = c.post("/api/receipts", files={"file": ("r.png", png(), "image/png")}, headers=HD); assert r.status_code == 200, r.text
    return wait(c, r.json()["id"])


def test_auth_and_csrf(c):
    assert TestClient(main.app).get("/api/items").status_code == 401
    assert c.post("/api/run/gmail").status_code == 403
    assert TestClient(main.app).get("/health").status_code == 200


def test_receipt_creates_item(c):
    loc = c.get("/api/locations").json()[0]["id"]
    d = upload(c, receipt(line("Dyson V15 Vacuum", 649.99, manufacturer="Dyson", model="SV47", warranty_expires="2028-12-20"), line("HDMI Cable", 9.99)))
    assert d["status"] == "pending", d
    hdr, req = STUB["claude"][0]
    assert req["output_config"]["format"]["type"] == "json_schema" and req["messages"][0]["content"][0]["source"]["media_type"] == "image/jpeg"
    before = len(homebox.all_items()); assert not any("Dyson" in x["name"] for x in homebox.all_items())
    b = d["data"]; b["items"][1]["include"] = False; b["location"] = loc
    r = c.post(f"/api/drafts/{d['id']}/save", json=b, headers=HD); assert r.json() == {"saved": 1}, r.text
    after = homebox.all_items(); assert len(after) == before + 1
    e = next(x for x in after if "Dyson" in x["name"])
    assert (e["purchasePrice"], e["purchaseFrom"], e["purchaseDate"][:10], e["warrantyExpires"][:10], e["modelNumber"]) == (649.99, "Best Buy", "2026-12-20", "2028-12-20", "SV47")
    assert (e.get("parent") or e["location"])["id"] == loc and e["notes"] == "Order A1" and [a["type"] for a in e["attachments"]] == ["receipt"]
    assert c.post(f"/api/drafts/{d['id']}/save", json=b, headers=HD).status_code == 400


def test_update_existing_keeps_everything(c):
    eid = homebox.create("LG OLED Television", c.get("/api/locations").json()[1]["id"], 2)
    tag = homebox.call("POST", "/tags", json={"name": "tv" + eid[:4]}).json()["id"]
    cur = homebox.get(eid)
    homebox.call("PUT", f"/entities/{eid}", json={k: cur[k] for k in homebox.KEEP if k in cur} | {"parentId": (cur.get("parent") or cur["location"])["id"], "entityTypeId": cur["entityType"]["id"], "tagIds": [tag], "notes": "mine", "purchasePrice": 1200, "insured": True, "fields": [{"type": "text", "name": "Room", "textValue": "Den"}]})
    old = homebox.get(eid); main.stale()
    d = upload(c, receipt(line("LG OLED Television", 999, serial="S9")))
    assert d["data"]["items"][0]["target"] == eid
    c.post(f"/api/drafts/{d['id']}/save", json=d["data"], headers=HD).raise_for_status()
    e = homebox.get(eid)
    assert e["purchasePrice"] == 1200 and e["serialNumber"] == "S9" and e["purchaseFrom"] == "Best Buy"
    for k in ("notes", "insured", "quantity", "assetId", "name"): assert e[k] == old[k], k
    assert [t["id"] for t in e["tags"]] == [tag] and e["fields"][0]["textValue"] == "Den" and (e.get("parent") or e["location"])["id"] == (old.get("parent") or old["location"])["id"]
    main.stale(); d = upload(c, receipt(line("LG OLED Television", 999))); d["data"]["items"][0]["overwrite"] = True
    c.post(f"/api/drafts/{d['id']}/save", json=d["data"], headers=HD).raise_for_status(); assert homebox.get(eid)["purchasePrice"] == 999


def test_failed_save_never_duplicates(c, monkeypatch):
    d = upload(c, receipt(line("Zebra Label Printer", 200)))
    real = homebox.attach
    monkeypatch.setattr(homebox, "attach", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("disk full")))
    assert c.post(f"/api/drafts/{d['id']}/save", json=d["data"], headers=HD).status_code == 400
    monkeypatch.setattr(homebox, "attach", real)
    c.post(f"/api/drafts/{d['id']}/retry", headers=HD); d = wait(c, d["id"]); assert d["status"] == "pending"
    c.post(f"/api/drafts/{d['id']}/save", json=d["data"], headers=HD).raise_for_status()
    z = [x for x in homebox.all_items() if "Zebra" in x["name"]]; assert len(z) == 1 and len(z[0]["attachments"]) == 1


def test_ai_errors_and_limit(c, monkeypatch):
    STUB["code"] = 401; d = upload(c, receipt()); assert d["status"] == "error" and "bad key" in d["error"]
    STUB["code"] = 200; STUB["reply"] = receipt(line("Thing", 5)); c.post(f"/api/drafts/{d['id']}/retry", headers=HD); assert wait(c, d["id"])["status"] == "pending"
    monkeypatch.setattr(config, "MAX_AI_CALLS_PER_DAY", 0); n = len(STUB["claude"])
    assert "Daily limit" in upload(c, receipt())["error"] and len(STUB["claude"]) == n
    assert c.post("/api/receipts", files={"file": ("x.exe", b"MZ123", "image/png")}, headers=HD).status_code == 400


def eml(mid, subj, body, pdf=False, dmarc="pass", sender="shop@x.com"):
    from email.message import EmailMessage
    m = EmailMessage(); m["Authentication-Results"] = f"mx.google.com; dkim=pass; dmarc={dmarc} header.from=x.com"
    m["From"] = sender; m["Subject"] = subj; m["Message-ID"] = mid; m["Date"] = "Mon, 28 Dec 2026 10:00:00 -0500"
    m.set_content("View in browser"); m.add_alternative(f"<style>x{{}}</style><p>{body}</p><script>bad()</script>", subtype="html")
    if pdf: m.add_attachment(b"%PDF-1.4 x", maintype="application", subtype="pdf", filename="inv.pdf")
    return m.as_bytes()


class Imap:
    boxes = {"me": [], "her": []}; log = []; bad = ""
    def __init__(s, host): assert host == "imap.gmail.com"
    def login(s, u, p):
        assert p == {"me": "ab", "her": "cd"}[u]; s.box = s.boxes[u]
        if u == s.bad: raise RuntimeError("Invalid credentials")
    def list(s): return "OK", [b'(\\HasNoChildren) "/" "INBOX"', b'(\\All \\HasNoChildren) "/" "[Gmail]/All Mail"']
    def select(s, f, readonly): s.log.append((f, readonly)); return "OK", []
    def uid(s, cmd, *a):
        if cmd == "SEARCH": s.log.append(a); return "OK", [" ".join(str(i + 1) for i in range(len(s.box))).encode()]
        assert "PEEK" in a[1]; raw = s.box[int(a[0]) - 1]
        return "OK", [(b"x", b"Message-ID: " + raw.split(b"Message-ID: ")[1].split(b"\n")[0] if "HEADER" in a[1] else raw), b")"]
    def logout(s): pass


@pytest.fixture
def box(monkeypatch):
    real = mail.fetch; monkeypatch.setattr(mail, "fetch", lambda *a, **k: real(*a, **k, connect=Imap))
    Imap.boxes = {"me": [], "her": []}; Imap.log = []; Imap.bad = ""; return Imap.boxes


def check(c): return c.post("/api/run/gmail", headers=HD).json()
def named(t): return [x for x in homebox.all_items() if t in x["name"]]


def test_gmail_auto_adds_everything(c, box):
    box["me"].append(eml("<1@x>", "Your order", "Router &amp; milk"))
    STUB["reply"] = receipt(line("Ubiquiti Router", 250), line("Lamp Bulb Socket", 4), line("Milk", 3, keeps=False, quantity=2), line("Eggs", 5, keeps=False), order_number="G1", vendor="Walmart")
    assert check(c) == {"count": 3, "error": ""}
    assert ('"[Gmail]/All Mail"', True) in Imap.log
    txt = STUB["claude"][0][1]["messages"][0]["content"][0]["text"]; assert "Router & milk" in txt and "bad()" not in txt
    r, b, g = named("Ubiquiti Router"), named("Lamp Bulb"), named("Walmart purchase")
    assert len(r) == len(b) == len(g) == 1 and g[0]["purchasePrice"] == 11 and "Milk, Eggs" in g[0]["notes"]
    for x in (r[0], b[0], g[0]): assert [t["name"] for t in x["tags"]] == ["Auto-added"] and [a["type"] for a in x["attachments"]] == ["receipt"]
    assert "Added Ubiquiti Router, Lamp Bulb Socket, Walmart purchase" in STUB["hooks"][0]["message"] and not [d for d in c.get("/api/drafts").json() if d["source"] == "gmail"]
    assert {i["name"] for i in c.get("/api/recent").json()} >= {"Ubiquiti Router"}
    n = len(STUB["claude"]); assert check(c)["count"] == 0 and len(STUB["claude"]) == n
    # same order again: shipped email with PDF, and a copy in the second mailbox
    box["me"].append(eml("<2@x>", "Shipped", "s", pdf=True)); box["her"].append(eml("<3@x>", "Fwd", "s")); assert check(c)["count"] == 0
    assert any(q[1]["messages"][0]["content"][0]["type"] == "document" for q in STUB["claude"]) and len(named("Ubiquiti Router")) == len(named("Walmart purchase")) == 1


def test_gmail_unnamed_ads_and_buying_again(c, box):
    STUB["reply"] = receipt(order_number="Z9", vendor="Amazon", total=31.5); box["her"].append(eml("<4@x>", "Ordered", "x")); assert check(c)["count"] == 1 and named("Amazon purchase")[0]["purchasePrice"] == 31.5
    STUB["reply"] = receipt(line("TV", 900), is_purchase=False, order_number="Q"); box["me"].append(eml("<5@x>", "SALE", "x")); assert check(c)["count"] == 0
    e = homebox.create("Milwaukee Impact Driver"); STUB["reply"] = receipt(line("Milwaukee Impact Driver", 129), order_number="M1"); box["me"].append(eml("<6@x>", "o", "x")); check(c)
    assert len(named("Milwaukee Impact")) == 1 and homebox.get(e)["purchasePrice"] == 129
    STUB["reply"] = receipt(line("Milwaukee Impact Driver", 119), order_number="M2"); box["me"].append(eml("<7@x>", "o", "x")); check(c)
    assert sorted(x["purchasePrice"] for x in named("Milwaukee Impact")) == [119, 129]


def test_gmail_matches_hand_entered_purchase(c, box):
    """Items typed in by hand on the day they were bought, with tax in the price and slightly different names."""
    mine = {n: homebox.create(n) for n in ("Acme Blue Enamel Camping Mug 12oz B7", "Acme Red Enamel Soup Bowl", "Acme Green Enamel Soup Bowl")}
    for i in mine.values(): homebox.update(i, {"purchasePrice": 23.37, "purchaseDate": "2026-11-02", "purchaseFrom": "Example Shop"})
    n = len(homebox.all_items())
    STUB["reply"] = receipt(line("Acme Blue Enamel Camping Mug 12oz", 19.99), line("Acme Green Enamel Soup Bowl", 6.95), line("Acme Steel Kettle", 5), vendor="Example Shop", date="2026-11-03", order_number="E1")
    box["me"].append(eml("<20@x>", "Order confirmed", "x")); assert check(c)["count"] == 3 and len(homebox.all_items()) == n + 1
    for name, i in mine.items():
        e = homebox.get(i); assert e["purchasePrice"] == 23.37 and len(e["attachments"]) == (0 if "Red" in name else 1)


def test_move_old_receipts(c, box):
    value = lambda: homebox.call("GET", "/groups/statistics").json()["totalItemPrice"]
    STUB["reply"] = receipt(line("Taco", 9, keeps=False), vendor="Panda", order_number="P1"); box["me"].append(eml("<40@x>", "Receipt", "x")); check(c)
    mine = homebox.create("Big purchase"); old = named("Panda purchase")[0]; before = value()
    assert "no collection" in main.run_job("move", main.move_receipts)["error"]
    gid = homebox.call("POST", "/groups", json={"name": "Receipts"}).json()["id"]
    try:
        r = main.run_job("move", main.move_receipts); assert not r["error"] and r["count"] >= 1, r
        assert not named("Panda purchase") and named("Big purchase")[0]["id"] == mine and homebox.get(old["id"])["archived"] and value() < before
        with homebox.collection(gid):
            rows = [homebox.get(x["id"]) for x in homebox.call("GET", "/entities", params={"pageSize": 100}).json()["items"]]
            p = [x for x in rows if x["name"] == old["name"]]; assert len(p) == 1
            p = p[0]; assert (p["purchasePrice"], p["purchaseFrom"], p["purchaseDate"][:10], p["notes"]) == (9, "Panda", old["purchaseDate"][:10], old["notes"]) and (p.get("parent") or p["location"])["name"] == "Other"
            assert homebox.download(p["id"], p["attachments"][0]["id"]).startswith(b"From: shop@x.com") and p["attachments"][0]["type"] == "receipt"
        assert main.run_job("move", main.move_receipts) == {"count": 0, "error": ""}
    finally:
        with homebox.collection(gid): homebox.call("DELETE", "/groups")


def test_receipts_collection(c, box):
    """Groceries and subscriptions stay out of the main collection once a Receipts collection exists."""
    value = lambda: homebox.call("GET", "/groups/statistics").json()["totalItemPrice"]
    gid = homebox.call("POST", "/groups", json={"name": "Receipts"}).json()["id"]
    try:
        n, v = len(homebox.all_items()), value()
        STUB["reply"] = receipt(line("Bread", 4, keeps=False), line("Cast Iron Skillet", 30), category="groceries", vendor="Food Lion", order_number="R1"); box["me"].append(eml("<30@x>", "Receipt", "x")); assert check(c) == {"count": 2, "error": ""}
        STUB["reply"] = receipt(line("Monthly plan", 11.99, keeps=False), category="subscriptions", vendor="Netflix", order_number="R2"); box["her"].append(eml("<31@x>", "Receipt", "x")); assert check(c) == {"count": 1, "error": ""}
        assert len(homebox.all_items()) == n + 1 and round(value() - v, 2) == 30 and not named("Food Lion") and not named("Netflix")
        with homebox.collection(gid):
            rows = homebox.call("GET", "/entities", params={"pageSize": 100}).json()["items"]; got = [homebox.get(x["id"]) for x in rows if not x["entityType"]["isLocation"]]
            where = {x["name"].split(" purchase")[0]: (x.get("parent") or x["location"])["name"] for x in got}
            assert where == {"Food Lion": "Groceries", "Netflix": "Subscriptions"} and round(value(), 2) == 15.99
            assert all([a["type"] for a in x["attachments"]] == ["receipt"] and [t["name"] for t in x["tags"]] == ["Auto-added"] for x in got)
        # one that waited for review ends up in the same place, and the location is reused
        STUB["reply"] = receipt(line("Eggs", 5, keeps=False), category="groceries", vendor="Kroger", order_number="R3"); box["me"].append(eml("<32@x>", "Receipt", "x", dmarc="fail")); check(c)
        d = next(d for d in c.get("/api/drafts").json() if d["data"].get("vendor") == "Kroger"); c.post(f"/api/drafts/{d['id']}/save", json=d["data"], headers=HD).raise_for_status()
        with homebox.collection(gid): assert len(homebox.locations()) == len({x["name"] for x in homebox.locations()}) and "Kroger" in str(homebox.call("GET", "/entities", params={"pageSize": 100}).json())
        assert not named("Kroger")
    finally:
        with homebox.collection(gid): homebox.call("DELETE", "/groups")


def test_payment_emails_do_not_double_up(c, box):
    """One order, two emails: the store's and the payment service's, with different names, prices and order numbers."""
    k = iter(range(70, 99))
    def send(reply, sender="shop@x.com", **kw):
        STUB["reply"] = reply; box["me"].append(eml(f"<{next(k)}@x>", "o", "x", sender=sender, **kw)); r = check(c); assert not r["error"]; return r["count"]
    live = lambda t: [x for x in homebox.all_items() if t in x["name"] and not x["archived"]]
    KL = "Klarna <noreply-us@klarna.com>"
    store = lambda n, **kw: receipt(line("Zephyr E1 Purifier (X2D)", 189), vendor="Zephyr Lab", total=177.5, order_number=f"S{n}", date="2026-12-31", **kw)
    pay = lambda n, total=177.5, day="2026-12-31", v="Zephyr Lab USA": receipt(line("Zephyr E1 Purifier", 165.88), vendor=v, total=total, order_number=f"K{n}", date=day)
    # payment email first: added, then replaced by the store's
    assert send(pay(1), KL) == 1 and [x["purchasePrice"] for x in live("Zephyr")] == [165.88]
    first = live("Zephyr")[0]["id"]
    assert send(store(1)) == 1 and [x["purchasePrice"] for x in live("Zephyr")] == [189]
    old = homebox.get(first); assert old["archived"] and old["attachments"]  # set aside, not deleted
    assert send(pay(1), KL) == 0  # the next installment email
    # store first: the payment email is skipped; a second identical order still counts
    assert send(store(2)) == 1 and send(pay(2), KL) == 0 and len(live("Zephyr")) == 2
    # a different amount, day or store is a different purchase, and so is a payment email with no store email
    assert send(store(3)) == 1 and send(pay(3, total=99), KL) == 1 and send(pay(4, day="2026-12-20"), KL) == 1 and send(pay(5, v="Other Shop"), KL) == 1
    assert len(live("Zephyr")) == 6
    # a store name in another alphabet, paid with Link
    shop = lambda n: receipt(vendor="章贡区", total=12, order_number=n, category="subscriptions")
    assert send(shop("L1"), "notifications@link.com") == 1 and send(shop("L2"), "invoice@stripe.com") == 1 and len(live("章贡区")) == 1
    # a store email Gmail can't verify must not archive anything
    assert send(receipt(line("Quill Lamp", 40), vendor="Quill", total=42, order_number="Q1"), "a@paypal.com") == 1
    assert send(receipt(line("Quill Lamp Brass", 41), vendor="Quill", total=42, order_number="Q2"), dmarc="fail") == 1 and len(live("Quill")) == 1


def test_gmail_without_a_price_waits(c, box):
    n = len(homebox.all_items()); STUB["reply"] = receipt(line("Folding Chair", 0), order_number="N1"); box["me"].append(eml("<22@x>", "On its way", "x"))
    assert check(c)["count"] == 1 and len(homebox.all_items()) == n and any("Folding Chair" in str(d) for d in c.get("/api/drafts").json())


def test_pdf_goes_with_its_email(c, box):
    STUB["reply"] = receipt(is_purchase=False); box["me"].append(eml("<21@x>", "Your refund from X", "Refund issued to your card", pdf=True)); assert check(c)["count"] == 0
    blocks = STUB["claude"][0][1]["messages"][0]["content"]; assert blocks[0]["type"] == "document" and "Your refund from X" in blocks[1]["text"]


def test_gmail_unverified_waits_and_failures(c, box, monkeypatch):
    n = len(homebox.all_items()); STUB["reply"] = receipt(line("Geek Squad Renewal", 399), order_number="S1"); box["me"].append(eml("<8@x>", "Invoice", "x", dmarc="fail"))
    assert check(c)["count"] == 1 and len(homebox.all_items()) == n and any("Geek" in str(d) for d in c.get("/api/drafts").json())
    # one bad login doesn't stop the other; an outage retries instead of losing the email
    Imap.bad = "me"; STUB["reply"] = receipt(line("Garden Hose Reel", 60), order_number="H1"); box["her"].append(eml("<9@x>", "o", "x")); STUB["code"] = 529
    e = check(c)["error"]; assert "me: Invalid credentials" in e and "her:" in e and not named("Garden Hose")
    STUB["code"] = 200; check(c); assert len(named("Garden Hose")) == 1
    monkeypatch.setattr(config, "MAX_AI_CALLS_PER_DAY", 0); Imap.bad = ""; box["me"].append(eml("<10@x>", "o", "x")); k = len(STUB["claude"]); assert "daily AI limit" in check(c)["error"] and len(STUB["claude"]) == k


def test_warranty_alerts(c):
    t = db.now().date(); ids = {n: homebox.create(f"W{n}") for n in (5, 60, -3)}
    for n, i in ids.items(): homebox.update(i, {"warrantyExpires": (t + timedelta(days=n)).isoformat()})
    STUB["hook_code"] = 500; assert c.post("/api/run/warranty", headers=HD).json()["error"]
    STUB.update(hook_code=200, hooks=[]); assert c.post("/api/run/warranty", headers=HD).json()["count"] == 1
    assert "W5: warranty ends in 5 days" in STUB["hooks"][0]["message"]
    assert c.post("/api/run/warranty", headers=HD).json()["count"] == 0


def test_gaps(c):
    eid = homebox.create("Gap Lamp"); main.stale(); get = lambda: next(i for i in c.get("/api/items").json() if i["id"] == eid)
    assert get()["missing"] == ["price", "photo", "receipt", "manual"]
    c.post(f"/api/items/{eid}/attach", data={"kind": "photo"}, files={"file": ("a.png", png((4000, 3000)), "image/png")}, headers=HD).raise_for_status()
    c.post(f"/api/items/{eid}/attach", data={"kind": "manual"}, files={"file": ("a.pdf", b"%PDF-1.4 x", "application/pdf")}, headers=HD).raise_for_status()
    assert c.post(f"/api/items/{eid}/fields", data={"purchasePrice": 42.5, "modelNumber": "M"}, headers=HD).json()["changed"] == ["purchasePrice", "modelNumber"]
    c.post(f"/api/items/{eid}/skip", data={"gap": "receipt"}, headers=HD); assert get()["missing"] == [] and get()["purchasePrice"] == 42.5
    STUB["reply"] = dict(manufacturer="LG", model="X", serial="1", warranty_expires="", warranty_details="", price=0, vendor="", date="")
    assert c.post("/api/read-label", files={"file": ("a.png", png(), "image/png")}, headers=HD).json()["modelNumber"] == "X"


def test_many_items_paging(c):
    for i in range(105): homebox.create(f"Bulk {i}")
    names = [i["name"] for i in homebox.all_items()]; assert sum(n.startswith("Bulk ") for n in names) == 105
    s = c.get("/api/status").json(); assert s["homebox"]["ok"], s
