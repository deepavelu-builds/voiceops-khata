"""Gemini function declarations for the shop tools, plus a safe dispatcher.

Tool arguments come from the model, so every call is filtered to known
parameters and run in a worker thread (the Firestore client is synchronous).
"""
import asyncio
import logging

from google.genai import types

from app.tools import store

logger = logging.getLogger("voiceops.tools")


def _text(description):
    return types.Schema(type="STRING", description=description)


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
        description="Save a draft permanently. Call ONLY after the owner clearly says yes to the read-back.",
        parameters=types.Schema(
            type="OBJECT",
            properties={"draft_id": _text("draft_id returned by prepare_entry")},
            required=["draft_id"],
        ),
    ),
    types.FunctionDeclaration(
        name="cancel_entry",
        description="Discard a draft when the owner says no or wants to change it.",
        parameters=types.Schema(
            type="OBJECT",
            properties={"draft_id": _text("draft_id returned by prepare_entry")},
            required=["draft_id"],
        ),
    ),
])]

_HANDLERS = {
    "lookup_customer": (store.lookup_customer, {"customer_name"}),
    "check_stock": (store.check_stock, {"item_name"}),
    "prepare_entry": (store.prepare_entry, {"entry_type", "customer_name", "items", "payment_amount"}),
    "confirm_entry": (store.confirm_entry, {"draft_id"}),
    "cancel_entry": (store.cancel_entry, {"draft_id"}),
}


async def run_tool(name, args):
    """Run one tool call from Gemini and always return a JSON-safe dict."""
    handler = _HANDLERS.get(name)
    if handler is None:
        return {"status": "unknown_tool", "retryable": False}
    func, allowed = handler
    clean = {k: v for k, v in (args or {}).items() if k in allowed}
    try:
        return await asyncio.to_thread(func, **clean)
    except TypeError:
        return {"status": "invalid", "retryable": False, "message": "Missing or wrong arguments."}
    except Exception:
        logger.exception("Tool %s failed", name)
        return {"status": "error", "retryable": False, "message": "The shop database is not reachable right now."}
