"""Firestore data layer for the demo kirana shop: customers, inventory, ledger and receipts.

Every change to money or stock happens inside a Firestore transaction, so an
entry is either fully saved (ledger + stock + balance + receipt) or not saved.
All functions return small JSON-safe dicts that are sent back to Gemini or the dashboard.
"""
import datetime
import os
import re

from google.cloud import firestore

SHOP_ID = os.environ.get("SHOP_ID", "sharma-kirana")
SHOP_NAME = "Velu Stores"
MAX_ITEMS_PER_ENTRY = 20
MAX_QUANTITY = 1000
MAX_PAYMENT = 100000
MAX_NAME_LEN = 60
DUPLICATE_WINDOW_SECONDS = 120
ENTRY_TYPES = ("credit_sale", "cash_sale", "payment")
_ID_RE = re.compile(r"^[A-Za-z0-9]{1,40}$")  # blocks path tricks like "../"

_db = None


def _client():
    global _db
    if _db is None:
        _db = firestore.Client(project=os.environ.get("GOOGLE_CLOUD_PROJECT") or None)
    return _db


def _shop():
    return _client().collection("shops").document(SHOP_ID)


def _ledger():
    return _shop().collection("ledger")


def _norm(text):
    """Lowercase, trim, and collapse repeated letters so daal=dal, chaawal=chawal, aata=atta."""
    text = re.sub(r"\s+", " ", str(text or "")).strip().lower()[:MAX_NAME_LEN]
    return re.sub(r"(.)\1+", r"\1", text)


def _qty(q):
    return int(q) if float(q).is_integer() else q


def _iso(value):
    return value.isoformat() if hasattr(value, "isoformat") else None


def _invalid_id():
    return {"status": "invalid", "retryable": False, "message": "Unknown id."}


def valid_id(value):
    return bool(_ID_RE.match(str(value or "")))


def _find(collection, spoken_name):
    """Match a spoken name against each document's name and aliases.

    Returns ((doc_id, data), []) on a unique match, or (None, candidate_names).
    """
    wanted = _norm(spoken_name)
    if not wanted:
        return None, []
    rows = [(d.id, d.to_dict()) for d in _shop().collection(collection).stream()]

    def names(row):
        data = row[1]
        return [_norm(data.get("name"))] + [_norm(a) for a in data.get("aliases", [])]

    exact = [r for r in rows if wanted in names(r)]
    if len(exact) == 1:
        return exact[0], []
    partial = [r for r in rows if any(n and (wanted in n or n in wanted) for n in names(r))]
    if len(partial) == 1 and not exact:
        return partial[0], []
    return None, [r[1].get("name") for r in (exact or partial)]


def _not_found(kind, spoken, candidates):
    if candidates:
        return {"status": "ambiguous", "retryable": False, "candidates": candidates[:5],
                "message": f"More than one {kind} matches '{spoken}'. Ask the owner which one."}
    return {"status": "not_found", "retryable": False,
            "message": f"No {kind} called '{spoken}' in this shop. Ask the owner to repeat it."}


def lookup_customer(customer_name):
    row, candidates = _find("customers", customer_name)
    if not row:
        return _not_found("customer", _norm(customer_name), candidates)
    data = row[1]
    return {"status": "ok", "customer": data["name"], "balance_due": data.get("balance", 0),
            "credit_limit": data.get("credit_limit", 0)}


def _ist_time(value):
    try:
        from datetime import timedelta, timezone
        return value.astimezone(timezone(timedelta(hours=5, minutes=30))).strftime("%I:%M %p").lstrip("0")
    except Exception:
        return ""


def check_status(customer_name):
    """Read-only: entries waiting for owner approval for a customer, plus their latest decided entry."""
    row, candidates = _find("customers", customer_name)
    if not row:
        return _not_found("customer", _norm(customer_name), candidates)
    cid, data = row
    try:
        from google.cloud.firestore_v1.base_query import FieldFilter
        query = _ledger().where(filter=FieldFilter("customer_id", "==", cid))
    except ImportError:
        query = _ledger().where("customer_id", "==", cid)
    entries = [d.to_dict() or {} for d in query.stream()]
    pending = [e for e in entries if e.get("status") == "pending_approval"]
    decided = []
    for e in entries:
        if e.get("status") == "committed" and e.get("committed_at"):
            outcome = "approved_by_owner" if e.get("approved_by_owner") else "saved"
            decided.append((e["committed_at"], outcome, e))
        elif e.get("status") == "rejected" and e.get("rejected_at"):
            decided.append((e["rejected_at"], "rejected_by_owner", e))
    decided.sort(key=lambda t: t[0], reverse=True)
    result = {"status": "ok", "customer": data["name"], "balance_due": data.get("balance", 0),
              "waiting_for_approval": [{"summary": e.get("summary", ""), "total": e.get("total", 0)}
                                       for e in pending[:3]]}
    result["recent_entries"] = [{"outcome": outcome, "summary": e.get("summary", ""),
                                 "total": e.get("total", 0), "time": _ist_time(when)}
                                for when, outcome, e in decided[:3]]
    result["next_step"] = ("If waiting_for_approval is empty, tell the owner nothing is waiting, then briefly "
                           "mention each of recent_entries (newest first) with its outcome and time. If something is waiting, remind the owner to tap Approve "
                           "or Reject on the owner dashboard.")
    return result


def check_stock(item_name):
    row, candidates = _find("inventory", item_name)
    if not row:
        return _not_found("item", _norm(item_name), candidates)
    data = row[1]
    return {"status": "ok", "item": data["name"], "in_stock": data.get("stock", 0),
            "unit": data.get("unit", ""), "price_per_unit": data.get("price", 0)}


def _summary(entry_type, customer, lines, total, balance_after):
    item_text = ", ".join(
        f"{_qty(l['quantity'])} {l['unit']} {l['name']} = Rs {l['amount']}" for l in lines
    )
    if entry_type == "payment":
        return f"Payment of Rs {total} from {customer[1]['name']}. Balance due after: Rs {balance_after}."
    if entry_type == "cash_sale":
        return f"Cash sale: {item_text}. Total Rs {total}."
    return (f"Udhaar for {customer[1]['name']}: {item_text}. Total Rs {total}. "
            f"Balance due after: Rs {balance_after} (limit Rs {customer[1].get('credit_limit', 0)}).")


def _receipt_text(entry, balance_after, language="hi", item_data=None):
    """WhatsApp receipt in the customer's preferred language ("ta" = Tamil, otherwise Hinglish)."""
    name = entry.get("customer_name") or "Customer"
    total = entry.get("total")
    item_data = item_data or {}
    if language == "ta":
        items = ", ".join(
            f"{_qty(l['quantity'])} {l['unit']} {item_data.get(l['item_id'], {}).get('name_ta') or l['name']}"
            for l in entry.get("items", [])
        )
        if entry.get("entry_type") == "payment":
            body = f"₹{total} பணம் பெற்றுக்கொண்டோம்."
        else:
            body = f"உங்கள் கணக்கில் {items} (₹{total}) கடனாக எழுதப்பட்டது."
        return f"{SHOP_NAME}: வணக்கம் {name}! {body} மொத்த பாக்கி: ₹{balance_after}. நன்றி!"
    if entry.get("entry_type") == "payment":
        body = f"Rs {total} payment mil gaya."
    else:
        items = ", ".join(f"{_qty(l['quantity'])} {l['unit']} {l['name']}" for l in entry.get("items", []))
        body = f"Aapke khate mein {items} (Rs {total}) udhaar likha gaya."
    return f"{SHOP_NAME}: Namaste {name} ji! {body} Kul baaki: Rs {balance_after}. Dhanyavaad!"



def _recent_committed(limit=5):
    """Newest entries that have been committed (drafts have no committed_at)."""
    query = _ledger().order_by("committed_at", direction=firestore.Query.DESCENDING).limit(limit)
    return [(d.reference, d.to_dict() or {}) for d in query.stream()]


def _signature(entry_type, customer_id, lines, total):
    items = tuple(sorted((l["item_id"], float(l["quantity"])) for l in lines or []))
    return (entry_type, customer_id, total, items)


def _recent_duplicate(entry_type, customer_id, lines, total):
    """Seconds since an identical entry was saved, or None if there is no recent duplicate."""
    wanted = _signature(entry_type, customer_id, lines, total)
    now = datetime.datetime.now(datetime.timezone.utc)
    for _, entry in _recent_committed():
        saved_at = entry.get("committed_at")
        if entry.get("status") != "committed" or not saved_at:
            continue
        age = (now - saved_at).total_seconds()
        if age > DUPLICATE_WINDOW_SECONDS:
            break
        if _signature(entry.get("entry_type"), entry.get("customer_id"),
                      entry.get("items"), entry.get("total")) == wanted:
            return int(age)
    return None


def prepare_entry(entry_type, customer_name="", items=None, payment_amount=0):
    """Validate an entry and save it as a draft (or send it for owner approval)."""
    if entry_type not in ENTRY_TYPES:
        return {"status": "invalid", "retryable": False,
                "message": "entry_type must be credit_sale, cash_sale or payment."}

    customer = None
    if entry_type in ("credit_sale", "payment"):
        customer, candidates = _find("customers", customer_name)
        if not customer:
            return _not_found("customer", _norm(customer_name), candidates)

    lines, total = [], 0
    if entry_type == "payment":
        try:
            amount = float(payment_amount)
        except (TypeError, ValueError):
            amount = 0
        if not 0 < amount <= MAX_PAYMENT:
            return {"status": "invalid", "retryable": False, "message": "Ask the owner for the payment amount."}
        total = int(round(amount))
    else:
        if not items:
            return {"status": "invalid", "retryable": False, "message": "Ask the owner which items and how much."}
        for raw in list(items)[:MAX_ITEMS_PER_ENTRY]:
            raw = raw if isinstance(raw, dict) else {}
            item, candidates = _find("inventory", raw.get("item_name"))
            if not item:
                return _not_found("item", _norm(raw.get("item_name")), candidates)
            try:
                qty = float(raw.get("quantity"))
            except (TypeError, ValueError):
                qty = 0
            if not 0 < qty <= MAX_QUANTITY:
                return {"status": "invalid", "retryable": False,
                        "message": f"Ask the owner how much {item[1]['name']}."}
            if qty > item[1].get("stock", 0):
                return {"status": "insufficient_stock", "retryable": False, "item": item[1]["name"],
                        "in_stock": item[1].get("stock", 0), "message": "Tell the owner there is not enough stock."}
            amount = int(round(item[1]["price"] * qty))
            lines.append({"item_id": item[0], "name": item[1]["name"], "quantity": qty,
                          "unit": item[1].get("unit", ""), "unit_price": item[1]["price"], "amount": amount})
            total += amount

    needs_approval, balance_after = False, None
    if customer:
        balance = customer[1].get("balance", 0)
        if entry_type == "credit_sale":
            balance_after = balance + total
            needs_approval = balance_after > customer[1].get("credit_limit", 0)
        else:
            balance_after = balance - total

    customer_id = customer[0] if customer else None
    duplicate_age = _recent_duplicate(entry_type, customer_id, lines, total)
    summary = _summary(entry_type, customer, lines, total, balance_after)
    ref = _ledger().document()
    ref.set({
        "status": "pending_approval" if needs_approval else "draft",
        "entry_type": entry_type,
        "customer_id": customer_id,
        "customer_name": customer[1]["name"] if customer else None,
        "items": lines,
        "total": total,
        "needs_owner_approval": needs_approval,
        "summary": summary,
        "created_at": firestore.SERVER_TIMESTAMP,
    })
    result = {"status": "ok", "draft_id": ref.id, "summary": summary, "total": total,
              "needs_owner_approval": needs_approval,
              "next_step": "Read the summary to the owner and ask yes or no before calling confirm_entry."}
    if duplicate_age is not None:
        result["possible_duplicate"] = True
        result["next_step"] = (f"Warn the owner: the same entry was saved {duplicate_age} seconds ago. "
                               "Ask if they really want to add it again.")
    if needs_approval:
        result["status"] = "pending_owner_approval"
        result["next_step"] = ("Tell the owner this goes over the credit limit, so it was sent to the "
                               "owner dashboard for approval. It is NOT saved yet. Do not call confirm_entry.")
    return result


@firestore.transactional
def _commit_in_transaction(transaction, ref, owner_approved=False):
    snap = ref.get(transaction=transaction)
    if not snap.exists:
        return {"status": "not_found", "retryable": False, "message": "That entry does not exist."}
    entry = snap.to_dict()
    status = entry.get("status")
    if owner_approved:
        if status != "pending_approval":
            return {"status": f"already_{status}", "retryable": False}
    else:
        if status == "pending_approval":
            return {"status": "pending_owner_approval", "retryable": False,
                    "message": "Waiting for owner approval on the dashboard. It is NOT saved yet."}
        if status != "draft":
            return {"status": f"already_{status}", "retryable": False}

    # Firestore needs all reads before any writes inside a transaction.
    inventory = _shop().collection("inventory")
    item_snaps = [(line, inventory.document(line["item_id"]).get(transaction=transaction))
                  for line in entry.get("items", [])]
    customer_ref = (_shop().collection("customers").document(entry["customer_id"])
                    if entry.get("customer_id") else None)
    customer_snap = customer_ref.get(transaction=transaction) if customer_ref else None

    for line, item_snap in item_snaps:
        if (item_snap.to_dict() or {}).get("stock", 0) < line["quantity"]:
            return {"status": "insufficient_stock", "retryable": False, "item": line["name"]}

    for line, item_snap in item_snaps:
        new_stock = (item_snap.to_dict() or {}).get("stock", 0) - line["quantity"]
        transaction.update(item_snap.reference, {"stock": new_stock})

    balance_after = None
    if customer_snap is not None and customer_snap.exists:
        customer = customer_snap.to_dict() or {}
        change = entry["total"] if entry["entry_type"] == "credit_sale" else -entry["total"]
        balance_after = customer.get("balance", 0) + change
        transaction.update(customer_ref, {"balance": balance_after})
        # Simulated WhatsApp receipt, saved in the same transaction as the entry.
        transaction.set(_shop().collection("receipts").document(), {
            "entry_id": ref.id,
            "customer_name": entry.get("customer_name"),
            "phone_masked": f"******{customer.get('phone_last4', '0000')}",
            "text": _receipt_text(entry, balance_after, customer.get("language", "hi"),
                    {line["item_id"]: (s.to_dict() or {}) for line, s in item_snaps}),
            "channel": "WhatsApp (simulated)",
            "created_at": firestore.SERVER_TIMESTAMP,
        })

    transaction.update(ref, {"status": "committed", "committed_at": firestore.SERVER_TIMESTAMP,
                             "approved_by_owner": owner_approved})
    return {"status": "committed", "summary": entry.get("summary", ""), "balance_due_after": balance_after,
            "message": "Saved and receipt sent. Now you may tell the owner it is done."}


def confirm_entry(draft_id):
    if not valid_id(draft_id):
        return _invalid_id()
    return _commit_in_transaction(_client().transaction(), _ledger().document(str(draft_id)))


def approve_entry(entry_id):
    """Owner approved an over-limit entry on the dashboard."""
    if not valid_id(entry_id):
        return _invalid_id()
    return _commit_in_transaction(_client().transaction(), _ledger().document(str(entry_id)),
                                  owner_approved=True)


def reject_entry(entry_id):
    if not valid_id(entry_id):
        return _invalid_id()
    ref = _ledger().document(str(entry_id))
    snap = ref.get()
    if not snap.exists or (snap.to_dict() or {}).get("status") != "pending_approval":
        return {"status": "not_found", "retryable": False, "message": "Nothing to reject."}
    ref.update({"status": "rejected", "rejected_at": firestore.SERVER_TIMESTAMP})
    return {"status": "rejected", "message": "Rejected by owner. Nothing was saved."}


def cancel_entry(draft_id):
    if not valid_id(draft_id):
        return _invalid_id()
    ref = _ledger().document(str(draft_id))
    snap = ref.get()
    if not snap.exists or (snap.to_dict() or {}).get("status") != "draft":
        return {"status": "not_found", "retryable": False, "message": "Nothing to cancel."}
    ref.update({"status": "cancelled"})
    return {"status": "cancelled", "message": "Draft discarded. Nothing was saved."}


def undo_last_entry():
    """Step 1 of undo: find the last saved entry and describe it. Changes nothing."""
    for ref, entry in _recent_committed():
        if entry.get("status") == "committed":
            return {"status": "ok", "entry_id": ref.id, "summary": f"Last saved entry: {entry.get('summary', '')}",
                    "next_step": "Ask the owner if they want to undo this entry. If yes, call reverse_entry."}
    return {"status": "not_found", "retryable": False, "message": "There is no saved entry to undo."}


@firestore.transactional
def _reverse_in_transaction(transaction, ref):
    snap = ref.get(transaction=transaction)
    entry = snap.to_dict() or {}
    if entry.get("status") != "committed":
        return {"status": f"already_{entry.get('status')}", "retryable": False}

    inventory = _shop().collection("inventory")
    item_snaps = [(line, inventory.document(line["item_id"]).get(transaction=transaction))
                  for line in entry.get("items", [])]
    customer_ref = (_shop().collection("customers").document(entry["customer_id"])
                    if entry.get("customer_id") else None)
    customer_snap = customer_ref.get(transaction=transaction) if customer_ref else None

    for line, item_snap in item_snaps:
        new_stock = (item_snap.to_dict() or {}).get("stock", 0) + line["quantity"]
        transaction.update(item_snap.reference, {"stock": new_stock})
    if customer_snap is not None and customer_snap.exists:
        change = entry["total"] if entry["entry_type"] == "credit_sale" else -entry["total"]
        new_balance = (customer_snap.to_dict() or {}).get("balance", 0) - change
        transaction.update(customer_ref, {"balance": new_balance})
    transaction.update(ref, {"status": "reversed", "reversed_at": firestore.SERVER_TIMESTAMP})
    return {"status": "reversed", "summary": f"Undone: {entry.get('summary', '')}",
            "message": "The entry was reversed. Stock and balance are restored."}


def reverse_entry(entry_id):
    """Step 2 of undo: reverse a saved entry. Only after the owner says yes."""
    if not valid_id(entry_id):
        return _invalid_id()
    return _reverse_in_transaction(_client().transaction(), _ledger().document(str(entry_id)))


def _entry_label(e):
    status = e.get("status")
    payment = "pay" in str(e.get("entry_type", ""))
    if status == "committed":
        if payment:
            return "Payment"
        return "Approved udhaar" if e.get("approved_by_owner") else "Udhaar"
    return {"pending_approval": "Waiting approval", "rejected": "Rejected", "cancelled": "Cancelled",
            "draft": "Draft", "reversed": "Reversed"}.get(status, str(status or "").replace("_", " ").title())


def _items_text(e):
    import re
    s = str(e.get("summary") or "")
    if ": " in s:
        s = s.split(": ", 1)[1]
    s = s.split(". Total")[0]
    return re.sub(r"\s*=\s*Rs\s*[0-9,]+.*$", "", s).strip()


def khata_records(history_limit=10):
    """Read-only data for the owner's Khata records tab: customers with history, and stock."""
    customers, by_id = [], {}
    for d in _shop().collection("customers").stream():
        c = d.to_dict() or {}
        row = {"name": c.get("name"), "language": c.get("language"), "balance": c.get("balance", 0),
               "credit_limit": c.get("credit_limit", 0), "history": []}
        customers.append(row)
        by_id[d.id] = row
    query = _ledger().order_by("created_at", direction=firestore.Query.DESCENDING).limit(300)
    for d in query.stream():
        e = d.to_dict() or {}
        row = by_id.get(e.get("customer_id"))
        if not row or len(row["history"]) >= history_limit:
            continue
        row["history"].append({
            "time": _iso(e.get("committed_at") or e.get("rejected_at") or e.get("created_at")),
            "label": _entry_label(e), "items": _items_text(e), "total": e.get("total", 0)})
    customers.sort(key=lambda c: str(c["name"] or ""))
    stock = []
    for d in _shop().collection("inventory").stream():
        i = d.to_dict() or {}
        stock.append({"name": i.get("name"), "name_ta": i.get("name_ta"),
                      "aliases": [a for a in (i.get("aliases") or [])][:2],
                      "price": i.get("price", 0), "unit": i.get("unit", ""), "stock": i.get("stock", 0),
                      "low": (i.get("stock", 0) or 0) <= 10})
    stock.sort(key=lambda s: str(s["name"] or ""))
    return {"customers": customers, "stock": stock}


def list_pending():
    """Entries waiting for owner approval, oldest first (for the dashboard)."""
    docs = _ledger().where(filter=firestore.FieldFilter("status", "==", "pending_approval")).stream()
    rows = [(d.id, d.to_dict() or {}) for d in docs]
    rows.sort(key=lambda r: _iso(r[1].get("created_at")) or "")
    return [{"id": doc_id, "customer_name": e.get("customer_name"), "summary": e.get("summary"),
             "total": e.get("total"), "created_at": _iso(e.get("created_at"))} for doc_id, e in rows]


def list_receipts(limit=10):
    """Latest simulated WhatsApp receipts, newest first (for the dashboard)."""
    query = (_shop().collection("receipts")
             .order_by("created_at", direction=firestore.Query.DESCENDING).limit(limit))
    return [{"id": d.id, "customer_name": r.get("customer_name"), "phone_masked": r.get("phone_masked"),
             "text": r.get("text"), "channel": r.get("channel"), "created_at": _iso(r.get("created_at"))}
            for d in query.stream() for r in [d.to_dict() or {}]]



# --- Phase 6: reply-time metrics and owner overview ---------------------------------------
from zoneinfo import ZoneInfo  # noqa: E402

_IST = ZoneInfo("Asia/Kolkata")
MAX_REPLY_MS = 30000


def record_metric(reply_ms):
    """Store one measured reply time (owner stops speaking -> first audio back), in ms."""
    try:
        value = int(reply_ms)
    except (TypeError, ValueError):
        return
    if 50 <= value <= MAX_REPLY_MS:
        _shop().collection("metrics").add({"reply_ms": value, "created_at": firestore.SERVER_TIMESTAMP})


def _start_of_today():
    return datetime.datetime.now(_IST).replace(hour=0, minute=0, second=0, microsecond=0)


def shop_summary():
    """Read-only: today's totals, pending approvals and top dues, for 'aaj ka hisaab'."""
    start = _start_of_today()
    saved = [d.to_dict() or {} for d in
             _ledger().where(filter=firestore.FieldFilter("committed_at", ">=", start)).stream()]
    committed = [e for e in saved if e.get("status") == "committed"]
    udhaar = sum(e.get("total", 0) or 0 for e in committed if e.get("entry_type") == "credit_sale")
    received = sum(e.get("total", 0) or 0 for e in committed if "pay" in str(e.get("entry_type", "")))
    pending = [d.to_dict() or {} for d in
               _ledger().where(filter=firestore.FieldFilter("status", "==", "pending_approval")).stream()]
    customers = [d.to_dict() or {} for d in _shop().collection("customers").stream()]
    customers.sort(key=lambda c: c.get("balance", 0) or 0, reverse=True)
    return {
        "status": "ok",
        "today": {"entries_saved": len(committed), "udhaar_total": udhaar, "payments_received": received},
        "waiting_for_approval": [{"customer": e.get("customer_name"), "total": e.get("total", 0)}
                                 for e in pending[:3]],
        "top_dues": [{"customer": c.get("name"), "balance_due": c.get("balance", 0),
                      "credit_limit": c.get("credit_limit", 0),
                      "over_limit": (c.get("balance", 0) or 0) > (c.get("credit_limit", 0) or 0)}
                     for c in customers[:3]],
        "next_step": ("Give a short spoken summary in the owner's language: entries saved today, udhaar total, "
                      "payments received, any entries waiting for approval (with names), and the one or two "
                      "customers who owe the most. Mention anyone over their credit limit."),
    }


def owner_overview():
    """KPIs and recent activity for the owner dashboard."""
    start = _start_of_today()
    saved_today = [d.to_dict() or {} for d in
                   _ledger().where(filter=firestore.FieldFilter("committed_at", ">=", start)).stream()]
    committed = [e for e in saved_today if e.get("status") == "committed"]
    receipts_today = sum(1 for _ in _shop().collection("receipts")
                         .where(filter=firestore.FieldFilter("created_at", ">=", start)).stream())
    pending = sum(1 for _ in _ledger()
                  .where(filter=firestore.FieldFilter("status", "==", "pending_approval")).stream())
    recent = (_shop().collection("metrics")
              .order_by("created_at", direction=firestore.Query.DESCENDING).limit(20).stream())
    reply_times = [(d.to_dict() or {}).get("reply_ms") for d in recent]
    reply_times = [m for m in reply_times if isinstance(m, (int, float))]

    activity = []
    for d in _ledger().order_by("created_at", direction=firestore.Query.DESCENDING).limit(10).stream():
        e = d.to_dict() or {}
        activity.append({"status": e.get("status"), "customer_name": e.get("customer_name"),
                         "total": e.get("total"), "summary": e.get("summary"),
                         "time": _iso(e.get("committed_at") or e.get("created_at"))})

    return {
        "kpis": {
            "udhaar_today": sum(e.get("total", 0) for e in committed if e.get("entry_type") == "credit_sale"),
            "entries_today": len(committed),
            "receipts_today": receipts_today,
            "pending": pending,
            "avg_reply_ms": int(sum(reply_times) / len(reply_times)) if reply_times else None,
            "reply_samples": len(reply_times),
        },
        "activity": activity,
    }
