"""HomeBox API client (tested against v0.27.1). Never deletes anything."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from contextvars import ContextVar

import httpx

from . import config

_client = httpx.Client(timeout=40)
_collection = ContextVar("collection", default="")  # blank is the API key owner's main collection

# Everything EntityUpdate accepts. PUT replaces the whole item, so every field is sent back.
KEEP = ("archived assetId description fields id insured lifetimeWarranty manufacturer modelNumber name notes "
        "notifyWarrantyExpiration purchaseDate purchaseFrom purchasePrice quantity serialNumber soldDate soldNotes "
        "soldPrice soldTo syncChildEntityLocations warrantyDetails warrantyExpires").split()


@contextmanager
def collection(cid):
    """Everything inside the block happens in this collection."""
    token = _collection.set(cid)
    try:
        yield
    finally:
        _collection.reset(token)


def collection_id(name):
    """The id of a collection this key can use, or '' when there is none by that name."""
    if not name:
        return ""
    return next((g["id"] for g in call("GET", "/groups/all").json() if g["name"].lower() == name.lower()), "")


def location_id(name):
    """A top-level location by name, created if it isn't there."""
    for x in locations():
        if x["name"].lower() == name.lower():
            return x["id"]
    types = [t for t in call("GET", "/entity-types").json() if t.get("isLocation")]
    if not types:
        raise RuntimeError("HomeBox has no location type.")
    return call("POST", "/entities", json={"name": name, "quantity": 1, "entityTypeId": types[0]["id"]}).json()["id"]


def call(method, path, **kw):
    if not (config.HOMEBOX_URL and config.HOMEBOX_API_KEY):
        raise RuntimeError("HOMEBOX_URL and HOMEBOX_API_KEY are not set.")
    try:
        r = _client.request(method, f"{config.HOMEBOX_URL}/api/v1{path}",
                            headers={"Authorization": f"Bearer {config.HOMEBOX_API_KEY}"}
                            | ({"X-Tenant": _collection.get()} if _collection.get() else {}), **kw)
    except httpx.HTTPError as e:
        raise RuntimeError(f"Can't reach HomeBox ({type(e).__name__}).") from e
    if r.status_code in (401, 403):
        raise RuntimeError("HomeBox rejected the API key.")
    if r.status_code >= 400:
        raise RuntimeError(f"HomeBox returned {r.status_code}: {r.text[:200]}")
    return r


def has_date(v):
    return bool(v) and not str(v).startswith("0001")


def get(eid):
    return call("GET", f"/entities/{eid}").json()


def locations():
    out = []

    def walk(nodes, prefix):
        for n in nodes or []:
            if n.get("type") == "location":
                name = prefix + n["name"]
                out.append({"id": n["id"], "name": name})
                walk(n.get("children"), name + " / ")

    walk(call("GET", "/entities/tree").json(), "")
    return out


def all_items():
    """Full detail for every non-location item. The list endpoint has no warranty or attachments."""
    found, page = {}, 1
    while True:
        d = call("GET", "/entities", params={"page": page, "pageSize": 100}).json()
        rows = d.get("items") or []
        new = [r for r in rows if r["id"] not in found]
        found.update({r["id"]: r for r in new})
        if not new or len(found) >= d.get("total", 0):
            break
        page += 1
    ids = [i for i, r in found.items() if not (r.get("entityType") or {}).get("isLocation")]
    with ThreadPoolExecutor(6) as ex:
        return list(ex.map(get, ids))


def item_type_id():
    types = [t for t in call("GET", "/entity-types").json() if not t.get("isLocation")]
    if not types:
        raise RuntimeError("HomeBox has no item type.")
    return next((t for t in types if t["name"].lower() == "item"), types[0])["id"]


def tag_id(name):
    for t in call("GET", "/tags").json():
        if t["name"].lower() == name.lower():
            return t["id"]
    return call("POST", "/tags", json={"name": name}).json()["id"]


def create(name, location_id="", quantity=1):
    body = {"name": name[:255], "quantity": quantity, "entityTypeId": item_type_id()}
    if location_id:
        body["parentId"] = location_id
    return call("POST", "/entities", json=body).json()["id"]


def update(eid, changes, overwrite=False, tag=""):
    """Fills blank fields. Existing values change only with overwrite=True. Returns the names changed."""
    cur = get(eid)
    body = {k: cur[k] for k in KEEP if k in cur}
    body["tagIds"] = [t["id"] for t in cur.get("tags") or []]
    body["entityTypeId"] = (cur.get("entityType") or {}).get("id")
    parent = cur.get("parent") or cur.get("location")
    if parent:
        body["parentId"] = parent["id"]
    changed = []
    if tag and tag not in body["tagIds"]:
        body["tagIds"].append(tag)
        changed.append("tag")
    for k, v in changes.items():
        if v in (None, ""):
            continue
        old = cur.get(k)
        blank = not old or (k in ("purchaseDate", "warrantyExpires") and not has_date(old))
        if (blank or overwrite) and v != old:
            body[k] = v
            changed.append(k)
    if changed:
        call("PUT", f"/entities/{eid}", json=body)
    return changed


def download(eid, aid):
    return call("GET", f"/entities/{eid}/attachments/{aid}").content


def attach(eid, data, filename, mime, kind, primary=False):
    call("POST", f"/entities/{eid}/attachments", files={"file": (filename, data, mime)},
         data={"type": kind, "name": filename, "primary": str(primary).lower()})
