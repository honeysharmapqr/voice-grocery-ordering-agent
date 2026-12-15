"""Reusable Zepto browser session.

The browser runs in its OWN private thread. Every method below can be called
from any thread (window, terminal...) and is automatically forwarded to that
thread. This fixes the error:
  "It looks like you are using Playwright Sync API inside the asyncio loop"

It NEVER pays. You pay yourself.

Zepto changes its page often. Lines marked  # SELECTOR  are the ones to fix
if something stops working (use: playwright codegen https://www.zepto.com).
"""
import math
import queue
import re
import threading
from dataclasses import dataclass
from typing import Callable, Optional
from urllib.parse import quote

from playwright.sync_api import TimeoutError as PWTimeout
from playwright.sync_api import sync_playwright

HOME = "https://www.zepto.com"
MAX_QTY = 10   # safety: never click ADD/+ more than this for one item


@dataclass
class AddResult:
    item: str
    status: str            # "added" | "partial" | "out_of_stock" | "not_found"
    quantity_added: int = 0
    product: str = ""      # product name seen on the page (best effort)
    message: str = ""


@dataclass
class CheckoutInfo:
    total: Optional[str] = None
    address: str = ""
    cod_available: bool = False
    cod_selected: bool = False
    message: str = ""


@dataclass
class OrderResult:
    ok: bool
    message: str


TOTAL_RE = re.compile(
    r"(?:to pay|grand total|bill total|total)[^₹\d]{0,25}₹\s*([\d,]+(?:\.\d{1,2})?)", re.I)


class ZeptoClient:
    def __init__(self, user_data_dir: str = "./zepto_session",
                 headless: bool = False,
                 wait_fn: Optional[Callable[[str], None]] = None):
        self.user_data_dir = user_data_dir
        self.headless = headless
        self._wait_fn = wait_fn or (lambda msg: input(f"{msg}\nPress Enter here when done... "))
        self._pw = None
        self._ctx = None
        self.page = None
        self._jobs = queue.Queue()
        self._thread = None
        self._cod_ready = False   # True only after COD was selected at checkout

    # ---------- private browser thread ----------
    def _loop(self):
        while True:
            job = self._jobs.get()
            if job is None:
                break
            fn, args, box, done = job
            try:
                box["value"] = fn(*args)
            except BaseException as e:      # pass the error back to the caller
                box["error"] = e
            done.set()

    def _run(self, fn, *args):
        box, done = {}, threading.Event()
        self._jobs.put((fn, args, box, done))
        done.wait()
        if "error" in box:
            raise box["error"]
        return box.get("value")

    # ---------- public API (safe to call from any thread) ----------
    def start(self):
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()
        self._run(self._start)
        return self

    def close(self):
        if self._thread and self._thread.is_alive():
            try:
                self._run(self._close)
            finally:
                self._jobs.put(None)

    def search(self, query: str):
        return self._run(self._search, query)

    def add_to_cart(self, query: str, quantity: int = 1, label: str = "",
                    pieces: int = 0) -> "AddResult":
        return self._run(self._add_to_cart, query, quantity, label, pieces)

    def get_cart_total(self) -> Optional[str]:
        return self._run(self._get_cart_total)

    def screenshot(self, path: str = "cart.png") -> str:
        return self._run(self._screenshot, path)

    def go_to_checkout(self) -> "CheckoutInfo":
        """Cart -> payment page, and select Cash on Delivery if offered. Does NOT place the order."""
        return self._run(self._go_to_checkout)

    def place_order(self) -> "OrderResult":
        """Click the final Place Order button. Only works right after COD was selected."""
        return self._run(self._place_order)

    def __enter__(self):
        return self.start()

    def __exit__(self, *exc):
        self.close()

    # ---------- everything below runs ONLY inside the browser thread ----------
    def _start(self):
        self._pw = sync_playwright().start()
        self._ctx = self._pw.chromium.launch_persistent_context(
            user_data_dir=self.user_data_dir,
            headless=self.headless,
            viewport={"width": 1280, "height": 900},
            args=["--disable-dev-shm-usage"],
        )
        self.page = self._ctx.pages[0] if self._ctx.pages else self._ctx.new_page()
        self.page.goto(HOME, wait_until="domcontentloaded", timeout=60000)
        self.page.wait_for_timeout(3000)
        self._ensure_location()

    def _close(self):
        try:
            if self._ctx:
                self._ctx.close()
        finally:
            if self._pw:
                self._pw.stop()

    def _ensure_location(self):
        try:
            # SELECTOR: text shown when no delivery location is set
            prompt = self.page.get_by_text(
                re.compile(r"select (your )?(delivery )?location", re.I)
            ).first
            if prompt.is_visible(timeout=2000):
                self._wait_fn("📍 In the Zepto browser window: set your delivery "
                              "location and log in (OTP) if asked.")
        except PWTimeout:
            pass

    def _is_visible(self, pattern: str) -> bool:
        try:
            return self.page.get_by_text(re.compile(pattern, re.I)).first.is_visible(timeout=1500)
        except Exception:
            return False

    @staticmethod
    def _card_text(btn) -> str:
        """Best-effort: all the text of the product card around the ADD button."""
        try:
            card = btn.locator("xpath=ancestor::a[1]").first  # SELECTOR
            return card.inner_text(timeout=1500)
        except Exception:
            return ""

    @staticmethod
    def _name_from_card(card: str) -> str:
        lines = [l.strip() for l in card.splitlines() if l.strip()]
        names = [l for l in lines[:8]
                 if not l.startswith("₹") and l.upper() != "ADD" and len(l) > 3]
        return max(names, key=len) if names else ""

    @staticmethod
    def _packs_needed(card: str, pieces: int):
        """How many packs give `pieces` pieces? Returns (packs, pieces_per_pack) or (None, None)."""
        for pat in (r"(\d+)\s*(?:pcs?|pieces?|units?|nos)\b",
                    r"(?:pack of|set of|box of)\s*(\d+)"):
            m = re.search(pat, card, re.I)
            if m and int(m.group(1)) > 0:
                per = int(m.group(1))
                return max(1, math.ceil(pieces / per)), per
        return None, None

    def _search(self, query: str):
        self.page.goto(f"{HOME}/search?query={quote(query)}",
                       wait_until="domcontentloaded", timeout=60000)
        try:
            self.page.wait_for_load_state("networkidle", timeout=8000)
        except PWTimeout:
            pass
        self.page.wait_for_timeout(1500)

    def _add_to_cart(self, query: str, quantity: int, label: str, pieces: int = 0) -> AddResult:
        label = label or query
        self._search(query)

        # SELECTOR: the "ADD" button on the first product card
        add_btn = self.page.get_by_role(
            "button", name=re.compile(r"^\s*add\s*$", re.I)
        ).first
        try:
            add_btn.wait_for(state="visible", timeout=8000)
        except PWTimeout:
            if self._is_visible(r"out of stock|sold out|notify me|currently unavailable"):
                return AddResult(label, "out_of_stock",
                                 message=f"'{label}' is out of stock")
            return AddResult(label, "not_found",
                             message=f"No ADD button for '{label}' "
                                     f"(not available, or the page layout changed)")

        card = self._card_text(add_btn)
        product = self._name_from_card(card)
        notes, need_check = [], False

        if pieces:                                   # e.g. "1 dozen" = 12 pieces
            packs, per = self._packs_needed(card, pieces)
            if packs:
                quantity = packs
                notes.append(f"{per} per pack, need {pieces} pieces -> {packs} pack(s)")
            else:
                quantity = 1
                need_check = True
                notes.append(f"could not read the pack size, added 1 pack - please check "
                             f"you have {pieces} pieces")
        quantity = max(quantity, 1)
        if quantity > MAX_QTY:
            quantity = MAX_QTY
            need_check = True
            notes.append(f"limited to {MAX_QTY} for safety")

        add_btn.click()
        added = 1
        for _ in range(quantity - 1):
            self.page.wait_for_timeout(600)
            # SELECTOR: the "+" stepper that replaces ADD after the first click
            plus = self.page.locator(
                "button[aria-label*='ncrease' i], button:has-text('+')"
            ).first
            try:
                plus.click(timeout=3000)
                added += 1
            except Exception:
                break

        status = "added" if (added >= quantity and not need_check) else "partial"
        shown = f" ({product})" if product else ""
        extra = f" [{'; '.join(notes)}]" if notes else ""
        return AddResult(label, status, added, product,
                         f"Added {added} x {label}{shown}{extra}")

    def _open_cart(self):
        # SELECTOR: the cart icon/button
        for loc in (
            self.page.get_by_role("button", name=re.compile("cart", re.I)),
            self.page.get_by_role("link", name=re.compile("cart", re.I)),
            self.page.locator("[aria-label*='cart' i], [data-testid*='cart' i]"),
        ):
            try:
                loc.first.click(timeout=2500)
                return
            except Exception:
                continue

    def _get_cart_total(self) -> Optional[str]:
        """Open the cart and try to read the total, e.g. '₹245'. None if unsure."""
        self._open_cart()
        self.page.wait_for_timeout(2500)
        try:
            text = self.page.inner_text("body", timeout=5000)
        except Exception:
            return None
        m = TOTAL_RE.search(text)
        return f"₹{m.group(1)}" if m else None

    def _go_to_checkout(self) -> CheckoutInfo:
        self._cod_ready = False
        info = CheckoutInfo()
        self._open_cart()
        self.page.wait_for_timeout(1500)

        # SELECTOR: button that moves from the cart to payment (NOT the final place-order button)
        proceed = self.page.get_by_role(
            "button", name=re.compile(r"proceed|checkout|select address|choose address", re.I)
        ).first
        try:
            proceed.click(timeout=5000)
            self.page.wait_for_timeout(3000)
        except Exception:
            pass   # maybe we are already on the payment screen

        try:
            body = self.page.inner_text("body", timeout=5000)
        except Exception:
            body = ""
        m = TOTAL_RE.search(body)
        info.total = f"₹{m.group(1)}" if m else None
        m = re.search(r"deliver(?:ing|y)?\s+(?:to|at)\s*[:\-]?\s*([^\n]{5,90})", body, re.I)
        info.address = m.group(1).strip() if m else ""

        # SELECTOR: the Cash on Delivery option
        cod = self.page.get_by_text(
            re.compile(r"cash on delivery|pay on delivery|\bcod\b", re.I)
        ).first
        try:
            cod.wait_for(state="visible", timeout=6000)
            info.cod_available = True
            cod.click(timeout=3000)
            self.page.wait_for_timeout(800)
            info.cod_selected = True
        except Exception:
            info.message = ("Cash on delivery is not offered for this cart/address, "
                            "or the page looks different from what I expect.")
        self._cod_ready = info.cod_selected
        return info

    def _place_order(self) -> OrderResult:
        if not self._cod_ready:
            return OrderResult(False, "Cash on delivery was not selected, so I did not place the "
                                      "order. Please finish in the browser.")
        self._cod_ready = False        # one click only - never place the same order twice
        # SELECTOR: the final order button
        btn = self.page.get_by_role(
            "button", name=re.compile(r"place order|confirm order|pay on delivery|order now", re.I)
        ).first
        try:
            btn.click(timeout=5000)
        except Exception:
            return OrderResult(False, "I could not find the Place Order button. "
                                      "Please click it yourself in the browser.")
        self.page.wait_for_timeout(4000)
        if self._is_visible(r"order (placed|confirmed)|placed successfully|arriving in|on its way"):
            return OrderResult(True, "Your order has been placed with cash on delivery.")
        return OrderResult(False, "I clicked Place Order but could not confirm it went through. "
                                  "Check the browser before trying again.")

    def _screenshot(self, path: str) -> str:
        self.page.screenshot(path=path)
        return path


if __name__ == "__main__":
    with ZeptoClient() as z:
        print(z.add_to_cart("Milk", 1))
        print("Cart total:", z.get_cart_total())
        input("Press Enter to close the browser...")
