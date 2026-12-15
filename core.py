"""Shared brain used by both agent.py (terminal) and gui.py (window)."""
import json
import re
from pathlib import Path

from langchain_core.tools import tool
from langchain_ollama import ChatOllama
from pydantic import BaseModel, Field

MODEL_NAME = "qwen2.5:7b"      # change to qwen2.5:3b if your laptop is slow
PREFS_FILE = Path(__file__).with_name("prefs.json")


# ---------- structured order ----------
class OrderItem(BaseModel):
    name: str = Field(description="Generic product name in simple English, e.g. 'milk', 'eggs'")
    quantity: int = Field(default=1, ge=1,
                          description="How many packets/units. NEVER 12 for a dozen.")
    pieces: int = Field(default=0, ge=0,
                        description="Total INDIVIDUAL pieces wanted when the user says dozen, "
                                    "half dozen or 'N pieces'. Otherwise 0.")
    brand: str = Field(default="", description="Brand ONLY if the user said one (e.g. 'Amul'), else empty")
    size: str = Field(default="", description="Weight/volume ONLY if the user said it (e.g. '500 ml', '1 kg'), else empty")


class Order(BaseModel):
    items: list[OrderItem] = Field(default_factory=list)


SYSTEM = (
    "You extract grocery items from a spoken order transcript (English, Hindi or Hinglish).\n"
    "For each distinct product return: name (simple English), quantity, pieces, "
    "and brand / size ONLY if the speaker said them.\n"
    "RULES:\n"
    "1. Counting words such as packet, packets, pack, bottle, unit are NOT a size. "
    "The number before them is the QUANTITY. Size is only a weight or volume, like 500 ml, 1 kg, 250 g, 1 litre.\n"
    "2. 'dozen' means 12 individual PIECES: set pieces=12 and quantity=1. Never set quantity=12. "
    "'half dozen' means pieces=6. This applies to ANY product (bananas, eggs, lemons...).\n"
    "3. If the speaker gives no number, quantity=1 and pieces=0.\n"
    "Examples:\n"
    "- 'Order 2 packet of milk and 1 bread' -> milk quantity 2; bread quantity 1.\n"
    "- 'three Amul butter 500 gram' -> butter quantity 3, brand Amul, size 500 g.\n"
    "- '1 dozen of bananas' -> bananas quantity 1, pieces 12.\n"
    "- 'half dozen eggs' -> eggs quantity 1, pieces 6.\n"
    "Translate names to simple English (doodh=milk, anda=eggs, aloo=potato, kela=banana). "
    "Number words: ek=1, do=2, teen=3, char=4, paanch=5.\n"
    "Ignore chit-chat. If no items are mentioned, return an empty list."
)

_parser = ChatOllama(model=MODEL_NAME, temperature=0).with_structured_output(Order)


def parse_order(transcript: str) -> Order:
    return _parser.invoke([("system", SYSTEM), ("human", transcript)])


# ---------- preferences ----------
def load_prefs() -> dict:
    try:
        data = json.loads(PREFS_FILE.read_text(encoding="utf-8"))
        return {k.lower(): v for k, v in data.items()}
    except Exception:
        return {}


def clean_size(size: str) -> str:
    """Safety net: 'packet' words are counts, not sizes."""
    s = size.strip()
    if re.fullmatch(r"\d*\s*(packet\(s\)|packets|packet|packs|pack|pkts|pkt)", s, re.I):
        return ""
    return s


def build_query(item: OrderItem, prefs: dict) -> str:
    """What to type in Zepto's search box."""
    if item.pieces:                                   # 'dozen': search plain, work out packs on the page
        return " ".join(x for x in (item.brand, item.name) if x)
    size = clean_size(item.size)
    if item.brand or size:                            # user was specific
        return " ".join(x for x in (item.brand, item.name, size) if x)
    key = item.name.lower().strip()
    return prefs.get(key) or prefs.get(key.rstrip("s")) or item.name


def summarize_order(order: Order, prefs: dict) -> str:
    parts = []
    for it in order.items:
        if it.pieces:
            parts.append(f"{it.pieces} pieces of {it.name}")
            continue
        q = build_query(it, prefs)
        extra = f" ({q})" if q.lower() != it.name.lower() else ""
        parts.append(f"{it.quantity} {it.name}{extra}")
    return ", ".join(parts)


# ---------- LangChain tool + adding everything ----------
def make_cart_tool(zepto, results: list):
    @tool
    def add_item_to_zepto_cart(query: str, quantity: int = 1, label: str = "", pieces: int = 0) -> str:
        """Search Zepto for a grocery item and add the top match to the cart."""
        r = zepto.add_to_cart(query, quantity, label, pieces)
        results.append(r)
        return r.message
    return add_item_to_zepto_cart


def add_all(zepto, order: Order, prefs: dict, log=print, on_start=None, on_item=None) -> list:
    """Add every item. on_start(i, query) / on_item(i, result) let a window show live progress."""
    results: list = []
    cart_tool = make_cart_tool(zepto, results)
    for i, it in enumerate(order.items):
        query = build_query(it, prefs)
        if on_start:
            on_start(i, query)
        log(f"🔎 Searching Zepto for: {query}")
        msg = cart_tool.invoke({"query": query, "quantity": it.quantity,
                                "label": it.name, "pieces": it.pieces})
        if on_item:
            on_item(i, results[-1])
        log(("✅ " if results[-1].status == "added" else "⚠️ ") + msg)
    return results


def build_report(results: list, total, closing: str = "Please check your cart and pay.") -> str:
    added = [f"{r.quantity_added} {r.item}" for r in results if r.status in ("added", "partial")]
    partial = [r.item for r in results if r.status == "partial"]
    missing = [r.item for r in results if r.status in ("out_of_stock", "not_found")]
    parts = []
    if added:
        parts.append("Added " + ", ".join(added) + ".")
    if partial:
        parts.append("Please check the quantity of " + ", ".join(partial) + ".")
    if missing:
        parts.append("I could not add " + ", ".join(missing) + ". It may be out of stock.")
    if total:
        parts.append(f"Your cart total is {total}.")
    else:
        parts.append("I could not read the cart total.")
    if closing:
        parts.append(closing)
    return " ".join(parts)
