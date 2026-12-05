"""Gemini function declarations for the shop tools, plus a safe dispatcher.

Tool arguments come from the model, so every call is filtered to known
parameters and run in a worker thread (the Firestore client is synchronous).

Safety lock: tools that change money or stock (confirm_entry, reverse_entry)
only run if the owner's latest words contain a clear "yes". This is checked on
the server, so the model cannot save an entry on its own.
"""
import asyncio
import logging
import re

from google.genai import types

from app.tools import store

logger = logging.getLogger("voiceops.tools")

# Words that count as a clear yes / no (Latin script, matched as whole words).
_YES_WORDS = {"haan", "han", "haa", "ha", "yes", "yeah", "yep", "ok", "okay", "theek", "thik",
              "sahi", "save", "confirm", "done", "karo", "sari", "seri", "aama", "aamam", "correct"}
_NO_WORDS = {"nahi", "nahin", "nai", "no", "nope", "mat", "illa", "illai", "venda", "vendam",
             "cancel", "wait", "ruko", "galat"}
# Same idea for Hindi (Devanagari) and Tamil script, matched as substrings.
_YES_SCRIPT = ["हाँ", "हां", "ठीक", "सही", "ओके", "ஆமா", "சரி", "ஓகே"]
_NO_SCRIPT = ["नहीं", "नही", "मत", "रुको", "இல்ல", "வேண்டாம்"]

# More natural confirmations heard at the counter (Tanglish / Hinglish / script).
_YES_WORDS |= {"pannalaam", "pannalam", "pannunga", "pannu", "podu", "podunga", "ezhuthu", "ezhudhu",
               "ezhuthunga", "aamaa", "aamaam", "haanji", "hanji", "kardo", "likho", "likhdo", "bilkul", "sure"}
_NO_WORDS |= {"venaam", "venam", "vendaam", "vendaa", "pannadhe", "pannathe", "pannaadhe", "mat", "nako"}
_YES_SCRIPT += ["பண்ணலாம்", "பண்ணுங்க", "பண்ணு", "போடு", "போடுங்க", "எழுது", "कर दो", "करो", "लिख दो", "बिल्कुल"]
_YES_SCRIPT += ["kar do", "likh do", "save karo", "save pannu"]
_NO_SCRIPT += ["வேணாம்", "வேணா", "வேண்டா", "பண்ணாத", "மாட்டேன்", "रहने दो", "मत करो"]

GATED_TOOLS = {"confirm_entry", "reverse_entry"}


def is_clear_yes(text):
    """True only if the text contains a yes word and no no-word."""
    t = str(text or "").lower()
    words = set(re.findall(r"[a-z]+", t))
    if words & _NO_WORDS or any(w in t for w in _NO_SCRIPT):
        return False
    return bool(words & _YES_WORDS) or any(w in t for w in _YES_SCRIPT)


def _text(description):
    return types.Schema(type="STRING", description=description)


def _id_param(description):
    return types.Schema(type="OBJECT", properties={"draft_id": _text(description)}, required=["draft_id"])


TOOLS = [types.Tool(function_declarations=[
    types.FunctionDeclaration(
        name="lookup_customer",
        description="Find a shop customer and get their current udhaar (credit) balance and credit limit.",
        parameters=types.Schema(
            type="OBJECT",
            properties={"customer_name": _text("Customer name as the owner said it, e.g. Ramesh")},
            required=["customer_name"],
        ),
    ),
    types.FunctionDeclaration(
        name="shop_summary",
        description="Read-only. Today's shop summary: entries saved, udhaar total, payments received, entries waiting for owner approval, and customers who owe the most. Use when the owner asks for today's hisaab or total, not about one customer.",
    ),
    types.FunctionDeclaration(
        name="check_status",
        description="Read-only. Check whether a customer has entries waiting for owner approval, and the latest approved, saved or rejected entry with its time. Use when the owner asks about approvals or pending entries.",
        parameters=types.Schema(
            type="OBJECT",
            properties={"customer_name": _text("Customer name as the owner said it, e.g. Murugan")},
            required=["customer_name"],
        ),
    ),
    types.FunctionDeclaration(
        name="check_stock",
        description="Check how much of an item is in stock and its price.",
        parameters=types.Schema(
            type="OBJECT",
            properties={"item_name": _text("Item name in any language, e.g. chawal, arisi, rice")},
            required=["item_name"],
        ),
    ),
    types.FunctionDeclaration(
        name="prepare_entry",
        description=(
            "Validate a shop entry and create a DRAFT. Nothing is saved until confirm_entry. "
            "Use credit_sale for udhaar, cash_sale for paid sales, payment when a customer pays back money."
        ),
        parameters=types.Schema(
            type="OBJECT",
            properties={
                "entry_type": types.Schema(
                    type="STRING", enum=["credit_sale", "cash_sale", "payment"],
                    description="Kind of entry",
                ),
                "customer_name": _text("Customer name. Required for credit_sale and payment."),
                "items": types.Schema(
                    type="ARRAY",
                    description="Items for credit_sale or cash_sale",
                    items=types.Schema(
                        type="OBJECT",
                        properties={
                            "item_name": _text("Item name, e.g. chawal"),
                            "quantity": types.Schema(type="NUMBER", description="Final corrected quantity"),
                        },
                        required=["item_name", "quantity"],
                    ),
                ),
                "payment_amount": types.Schema(type="NUMBER", description="Rupees paid, only for payment"),
            },
            required=["entry_type"],
        ),
    ),
    types.FunctionDeclaration(
        name="confirm_entry",
        description="Save a draft permanently. Call ONLY right after the owner clearly says yes to the read-back.",
        parameters=_id_param("draft_id returned by prepare_entry"),
    ),
    types.FunctionDeclaration(
        name="cancel_entry",
        description="Discard a draft when the owner says no or wants to change it.",
        parameters=_id_param("draft_id returned by prepare_entry"),
    ),
    types.FunctionDeclaration(
        name="undo_last_entry",
        description="When the owner wants to undo or remove the last saved entry, call this first. It only describes the entry.",
        parameters=types.Schema(type="OBJECT", properties={}),
    ),
    types.FunctionDeclaration(
        name="reverse_entry",
        description="Reverse a saved entry. Call ONLY after undo_last_entry and the owner clearly says yes.",
        parameters=types.Schema(
            type="OBJECT",
            properties={"entry_id": _text("entry_id returned by undo_last_entry")},
            required=["entry_id"],
        ),
    ),
])]

_HANDLERS = {
    "lookup_customer": (store.lookup_customer, {"customer_name"}),
    "check_stock": (store.check_stock, {"item_name"}),
    "prepare_entry": (store.prepare_entry, {"entry_type", "customer_name", "items", "payment_amount"}),
    "confirm_entry": (store.confirm_entry, {"draft_id"}),
    "shop_summary": (store.shop_summary, set()),
    "check_status": (store.check_status, {"customer_name"}),
    "cancel_entry": (store.cancel_entry, {"draft_id"}),
    "undo_last_entry": (store.undo_last_entry, set()),
    "reverse_entry": (store.reverse_entry, {"entry_id"}),
}


async def run_tool(name, args, last_user_text=""):
    """Run one tool call from Gemini and always return a JSON-safe dict."""
    handler = _HANDLERS.get(name)
    if handler is None:
        return {"status": "unknown_tool", "retryable": False}
    if name in GATED_TOOLS and not is_clear_yes(last_user_text):
        return {"status": "needs_clear_yes", "retryable": False,
                "message": "The owner has not clearly said yes. Ask them to confirm with haan or yes. Nothing was saved."}
    func, allowed = handler
    clean = {k: v for k, v in (args or {}).items() if k in allowed}
    try:
        return await asyncio.to_thread(func, **clean)
    except TypeError:
        return {"status": "invalid", "retryable": False, "message": "Missing or wrong arguments."}
    except Exception:
        logger.exception("Tool %s failed", name)
        return {"status": "error", "retryable": False, "message": "The shop database is not reachable right now."}
