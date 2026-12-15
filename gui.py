"""Zepto Voice Order - desktop window.   Run:  python gui.py

All heavy work (mic, Whisper, Qwen, browser) runs in background threads.
The window itself only draws things, so it never freezes.

PAYMENT MODES
  * "I'll pay myself"  - items go in the cart, you pay in the browser (default).
  * "Cash on delivery" - the app goes to checkout and selects COD, then shows a
    FINAL CHECK. The order is placed ONLY if you click the green button yourself
    (never by voice, to avoid a misheard "yes").
"""
import os
import queue
import threading
import tkinter as tk
import webbrowser
from tkinter import scrolledtext, ttk

from core import (add_all, build_query, build_report, load_prefs, parse_order,
                  summarize_order)
from voice import listen_yes_no, record, speak, transcribe
from zepto_client import ZeptoClient

# ---------- colours ----------
BG = "#0f172a"
CARD = "#1e293b"
FIELD = "#0b1220"
TEXT = "#e2e8f0"
MUTED = "#94a3b8"
ACCENT = "#7c3aed"
ACCENT_H = "#6d28d9"
GREEN = "#22c55e"
GREEN_H = "#16a34a"
RED = "#ef4444"
RED_H = "#dc2626"
AMBER = "#f59e0b"
DISABLED = "#475569"
FONT = "Segoe UI"


class App:
    def __init__(self, root: tk.Tk):
        self.root = root
        root.title("Zepto Voice Order")
        root.geometry("1020x720")
        root.minsize(960, 680)
        root.configure(bg=BG)

        self.ui_q = queue.Queue()        # worker -> window messages
        self.tasks = queue.Queue()       # window -> worker jobs
        self.decision = queue.Queue()    # button answers (True / False)
        self.prefs = load_prefs()
        self.zepto = None
        self.busy = False
        self._speak_on = True            # plain bool the worker thread can read safely

        self._build_style()
        self._build_ui()

        threading.Thread(target=self._worker, daemon=True).start()
        root.after(100, self._poll)
        root.protocol("WM_DELETE_WINDOW", self.on_close)

    # =====================================================================
    # look & feel
    # =====================================================================
    def _build_style(self):
        st = ttk.Style()
        st.theme_use("clam")
        st.configure(".", background=BG, foreground=TEXT, font=(FONT, 10))
        st.configure("TFrame", background=BG)
        st.configure("Card.TFrame", background=CARD)
        st.configure("TLabel", background=BG, foreground=TEXT)
        st.configure("Card.TLabel", background=CARD, foreground=TEXT)
        st.configure("Muted.TLabel", background=CARD, foreground=MUTED, font=(FONT, 9))
        st.configure("Title.TLabel", background=BG, foreground="#ffffff", font=(FONT, 22, "bold"))
        st.configure("Sub.TLabel", background=BG, foreground=MUTED, font=(FONT, 10))
        st.configure("CardTitle.TLabel", background=CARD, foreground="#ffffff", font=(FONT, 11, "bold"))
        st.configure("Total.TLabel", background=CARD, foreground=GREEN, font=(FONT, 28, "bold"))
        st.configure("Status.TLabel", background=CARD, foreground=TEXT, font=(FONT, 10))
        st.configure("Ask.TLabel", background=CARD, foreground="#ffffff", font=(FONT, 11, "bold"))

        def button(name, bg, hover):
            st.configure(name, background=bg, foreground="#ffffff", borderwidth=0,
                         focusthickness=0, padding=(14, 9), font=(FONT, 10, "bold"))
            st.map(name, background=[("disabled", DISABLED), ("active", hover)],
                   foreground=[("disabled", "#94a3b8")])
        button("Accent.TButton", ACCENT, ACCENT_H)
        button("Green.TButton", GREEN, GREEN_H)
        button("Red.TButton", RED, RED_H)
        button("Ghost.TButton", "#334155", "#475569")
        st.configure("Mic.TButton", font=(FONT, 14, "bold"), padding=(18, 14))
        st.map("Mic.TButton", background=[("disabled", DISABLED), ("active", ACCENT_H)],
               foreground=[("disabled", "#94a3b8")])

        st.configure("Card.TRadiobutton", background=CARD, foreground=TEXT, font=(FONT, 10))
        st.map("Card.TRadiobutton", background=[("active", CARD)], foreground=[("active", "#ffffff")])
        st.configure("Card.TCheckbutton", background=CARD, foreground=TEXT, font=(FONT, 10))
        st.map("Card.TCheckbutton", background=[("active", CARD)], foreground=[("active", "#ffffff")])

        st.configure("TEntry", fieldbackground=FIELD, foreground=TEXT, insertcolor=TEXT,
                     borderwidth=0, padding=8)
        st.configure("Treeview", background=FIELD, fieldbackground=FIELD, foreground=TEXT,
                     rowheight=32, borderwidth=0, font=(FONT, 10))
        st.configure("Treeview.Heading", background="#334155", foreground="#ffffff",
                     font=(FONT, 10, "bold"), borderwidth=0, padding=6)
        st.map("Treeview", background=[("selected", "#334155")])
        st.configure("Horizontal.TProgressbar", troughcolor=CARD, background=ACCENT,
                     borderwidth=0, thickness=6)

    def _card(self, parent, title=None, **pack):
        outer = ttk.Frame(parent, style="Card.TFrame", padding=14)
        outer.pack(**({"fill": "x", "pady": (0, 10)} | pack))
        if title:
            ttk.Label(outer, text=title, style="CardTitle.TLabel").pack(anchor="w", pady=(0, 8))
        return outer

    # =====================================================================
    # layout
    # =====================================================================
    def _build_ui(self):
        root = self.root

        # --- status bar (bottom) ---
        bar = ttk.Frame(root, style="Card.TFrame", padding=(14, 8))
        bar.pack(side="bottom", fill="x")
        self.status = tk.StringVar(value="Ready. Tap the microphone and speak your order.")
        ttk.Label(bar, textvariable=self.status, style="Status.TLabel").pack(side="left")
        self.progress = ttk.Progressbar(bar, mode="indeterminate", length=140)
        self.progress.pack(side="right")

        # --- header ---
        head = ttk.Frame(root, padding=(20, 16, 20, 6))
        head.pack(fill="x")
        ttk.Label(head, text="🛒  Zepto Voice Order", style="Title.TLabel").pack(anchor="w")
        ttk.Label(head, text="Speak or type your groceries. Review. Done.",
                  style="Sub.TLabel").pack(anchor="w")

        body = ttk.Frame(root, padding=(20, 8, 20, 12))
        body.pack(fill="both", expand=True)

        # --- right column: cart / payment / settings ---
        right = ttk.Frame(body, width=300)
        right.pack(side="right", fill="y", padx=(14, 0))
        right.pack_propagate(False)

        cart = self._card(right, "Cart total")
        self.total_var = tk.StringVar(value="₹ —")
        ttk.Label(cart, textvariable=self.total_var, style="Total.TLabel").pack(anchor="w")
        row = ttk.Frame(cart, style="Card.TFrame")
        row.pack(fill="x", pady=(8, 0))
        self.btn_total = ttk.Button(row, text="💰 Check total", style="Ghost.TButton",
                                    command=self.on_total)
        self.btn_total.pack(side="left")
        ttk.Button(row, text="📸 Screenshot", style="Ghost.TButton",
                   command=self.on_screenshot).pack(side="left", padx=6)

        pay = self._card(right, "Payment")
        self.pay_var = tk.StringVar(value="self")
        ttk.Radiobutton(pay, text="💳  I'll pay myself in the browser", value="self",
                        variable=self.pay_var, style="Card.TRadiobutton").pack(anchor="w", pady=2)
        ttk.Radiobutton(pay, text="💵  Cash on delivery", value="cod",
                        variable=self.pay_var, style="Card.TRadiobutton").pack(anchor="w", pady=2)
        ttk.Label(pay, style="Muted.TLabel", wraplength=250, justify="left",
                  text="With cash on delivery I stop at a FINAL CHECK. The order is placed "
                       "only when you click the green button. COD may not be offered for "
                       "every cart or address.").pack(anchor="w", pady=(8, 0))

        sett = self._card(right, "Settings")
        self.voice_confirm = tk.BooleanVar(value=True)
        self.speak_var = tk.BooleanVar(value=True)
        self.speak_var.trace_add("write", lambda *a: setattr(self, "_speak_on", self.speak_var.get()))
        ttk.Checkbutton(sett, text="Confirm by voice (say yes / no)", variable=self.voice_confirm,
                        style="Card.TCheckbutton").pack(anchor="w", pady=2)
        ttk.Checkbutton(sett, text="Speak replies out loud", variable=self.speak_var,
                        style="Card.TCheckbutton").pack(anchor="w", pady=2)

        # --- left column: order ---
        left = ttk.Frame(body)
        left.pack(side="left", fill="both", expand=True)

        order = self._card(left, "Your order")
        top = ttk.Frame(order, style="Card.TFrame")
        top.pack(fill="x")
        self.btn_mic = ttk.Button(top, text="🎤   Tap to speak", style="Accent.TButton",
                                  command=self.on_speak)
        self.btn_mic.configure(style="Accent.TButton")
        self.btn_mic.pack(side="left", ipadx=10, ipady=6)
        ttk.Label(top, text="…or type it  →", style="Muted.TLabel").pack(side="left", padx=(14, 6))
        self.entry = ttk.Entry(top)
        self.entry.pack(side="left", fill="x", expand=True)
        self.entry.bind("<Return>", lambda e: self.on_typed())
        self.btn_send = ttk.Button(top, text="Send", style="Ghost.TButton", command=self.on_typed)
        self.btn_send.pack(side="left", padx=(6, 0))
        ttk.Label(order, text="Example: 2 packets of milk and 1 dozen bananas",
                  style="Muted.TLabel").pack(anchor="w", pady=(6, 8))

        cols = ("item", "qty", "query", "status")
        self.tree = ttk.Treeview(order, columns=cols, show="headings", height=6, selectmode="none")
        for c, text, w in (("item", "Item", 110), ("qty", "Qty", 60),
                           ("query", "Searching for", 190), ("status", "Status", 190)):
            self.tree.heading(c, text=text, anchor="w")
            self.tree.column(c, width=w, anchor="w")
        self.tree.pack(fill="x")
        self.tree.tag_configure("ok", foreground=GREEN)
        self.tree.tag_configure("warn", foreground=AMBER)
        self.tree.tag_configure("bad", foreground=RED)
        self.tree.tag_configure("wait", foreground=MUTED)

        # confirm bar: lives in a holder so it always appears in the same place
        self.confirm_holder = ttk.Frame(left)
        self.confirm_holder.pack(fill="x")
        self.confirm_frame = ttk.Frame(self.confirm_holder, style="Card.TFrame", padding=14)
        self.confirm_label = ttk.Label(self.confirm_frame, text="", style="Ask.TLabel",
                                       wraplength=560, justify="left")
        self.confirm_label.pack(anchor="w")
        crow = ttk.Frame(self.confirm_frame, style="Card.TFrame")
        crow.pack(anchor="w", pady=(10, 0))
        self.btn_yes = ttk.Button(crow, text="✅ Yes", style="Green.TButton",
                                  command=lambda: self.decision.put(True))
        self.btn_no = ttk.Button(crow, text="❌ No", style="Red.TButton",
                                 command=lambda: self.decision.put(False))
        self.btn_yes.pack(side="left")
        self.btn_no.pack(side="left", padx=8)

        logcard = self._card(left, "Activity", fill="both", expand=True, pady=(0, 0))
        self.log_box = scrolledtext.ScrolledText(
            logcard, height=8, state="disabled", wrap="word", bg=FIELD, fg=TEXT,
            insertbackground=TEXT, relief="flat", borderwidth=0, font=("Consolas", 9),
            padx=8, pady=6)
        self.log_box.pack(fill="both", expand=True)

    # =====================================================================
    # thread-safe helpers (called from the worker)
    # =====================================================================
    def log(self, text):      self.ui_q.put(("log", text))
    def set_status(self, t):  self.ui_q.put(("status", t))
    def set_busy(self, b):    self.ui_q.put(("busy", b))

    def talk(self, text):
        """Show the message, and say it out loud unless speech is switched off."""
        self.log("🔊 " + text)
        if self._speak_on:
            speak(text)

    def show_confirm(self, show, text="", yes="✅ Yes", no="❌ No"):
        self.ui_q.put(("confirm", (show, text, yes, no)))

    def ask(self, text, use_voice, yes="✅ Yes", no="❌ No"):
        """Ask a yes/no question. Voice (optional) or buttons. Returns True/False."""
        while not self.decision.empty():                 # forget old clicks
            self.decision.get_nowait()
        self.show_confirm(True, text, yes, no)
        answer = None
        if use_voice:
            self.set_status("🔊 Say YES or NO (or click a button)")
            self.talk(text + " Say yes or no.")
            answer = listen_yes_no()
        if answer is None:
            try:
                answer = self.decision.get_nowait()
            except queue.Empty:
                self.set_status("Waiting for your click...")
                answer = self.decision.get()
        self.show_confirm(False)
        return answer

    # =====================================================================
    # window side
    # =====================================================================
    @staticmethod
    def _tag_for(text):
        if text.startswith("✅"): return "ok"
        if text.startswith("⚠"): return "warn"
        if text.startswith("❌"): return "bad"
        return "wait"

    def _poll(self):
        try:
            while True:
                kind, val = self.ui_q.get_nowait()
                if kind == "log":
                    self.log_box.configure(state="normal")
                    self.log_box.insert("end", val + "\n")
                    self.log_box.see("end")
                    self.log_box.configure(state="disabled")
                elif kind == "status":
                    self.status.set(val)
                elif kind == "busy":
                    self.busy = val
                    st = "disabled" if val else "normal"
                    for w in (self.btn_mic, self.btn_send, self.btn_total, self.entry):
                        w.configure(state=st)
                    if val:
                        self.progress.start(12)
                    else:
                        self.progress.stop()
                elif kind == "confirm":
                    show, text, yes, no = val
                    if show:
                        self.confirm_label.configure(text=text)
                        self.btn_yes.configure(text=yes)
                        self.btn_no.configure(text=no)
                        self.confirm_frame.pack(fill="x", pady=(0, 10))
                    else:
                        self.confirm_frame.pack_forget()
                elif kind == "table_set":
                    self.tree.delete(*self.tree.get_children())
                    for i, (item, qty, query) in enumerate(val):
                        self.tree.insert("", "end", iid=str(i), tags=("wait",),
                                         values=(item, qty, query, "⏳ waiting"))
                elif kind == "table_status":
                    i, text = val
                    if self.tree.exists(str(i)):
                        self.tree.set(str(i), "status", text)
                        self.tree.item(str(i), tags=(self._tag_for(text),))
                elif kind == "total":
                    self.total_var.set(val)
                elif kind == "quit":
                    self.root.destroy()
                    return
        except queue.Empty:
            pass
        self.root.after(100, self._poll)

    # ---------- button handlers (window thread) ----------
    def _submit(self, fn):
        self.set_busy(True)
        self.tasks.put(fn)

    def on_speak(self):
        if self.busy:
            return
        use_voice, pay = self.voice_confirm.get(), self.pay_var.get()
        self._submit(lambda: self.flow_order(use_voice, "", pay))

    def on_typed(self):
        text = self.entry.get().strip()
        if self.busy or not text:
            return
        self.entry.delete(0, "end")
        use_voice, pay = self.voice_confirm.get(), self.pay_var.get()
        self._submit(lambda: self.flow_order(use_voice, text, pay))

    def on_total(self):
        if self.busy:
            return
        self._submit(self.flow_total)

    def on_screenshot(self):
        for name in ("checkout.png", "cart.png"):
            if os.path.exists(name):
                try:
                    os.startfile(os.path.abspath(name))          # Windows
                except AttributeError:
                    webbrowser.open("file://" + os.path.abspath(name))
                return
        self.log("ℹ️ No screenshot yet - place an order first.")

    def on_close(self):
        if self.zepto:
            self.tasks.put(self._shutdown)
        else:
            self.root.destroy()

    # =====================================================================
    # worker side
    # =====================================================================
    def _worker(self):
        while True:
            fn = self.tasks.get()
            try:
                fn()
            except Exception as e:
                self.log(f"❌ Error: {e}")
                self.set_status("❌ Something went wrong - see the Activity box")
            finally:
                self.show_confirm(False)
                self.set_busy(False)

    def _wait_for_user(self, message):
        """Used by ZeptoClient when you must set your location / log in."""
        self.log("📍 " + message)
        self.set_status("Waiting for you in the Zepto browser window...")
        self.ask(message + "\nClick 'Done' when finished.", False, yes="✅ Done", no="Skip")

    def ensure_zepto(self):
        if self.zepto is None:
            self.set_status("🌐 Opening Zepto...")
            self.zepto = ZeptoClient(wait_fn=self._wait_for_user).start()

    @staticmethod
    def _status_text(r):
        if r.status == "added":
            return "✅ Added" + (f" - {r.product[:28]}" if r.product else "")
        if r.status == "partial":
            return "⚠️ Check quantity"
        if r.status == "out_of_stock":
            return "❌ Out of stock"
        return "❌ Not found"

    def flow_order(self, use_voice, typed, payment):
        # ---- 1. hear / read the order ----
        if typed:
            transcript = typed
        else:
            self.set_status("🎤 Listening... speak right after the beep")
            wav = record("order.wav", seconds=6)
            self.set_status("📝 Understanding your order...")
            transcript = transcribe(wav)
        self.set_status("📝 Understanding your order...")
        self.log(f"🗣️ Heard: {transcript}")
        order = parse_order(transcript)
        if not order.items:
            self.talk("I could not find any items. Please try again.")
            self.set_status("Ready. Tap the microphone and speak your order.")
            return

        rows = [(it.name, f"{it.pieces} pcs" if it.pieces else str(it.quantity),
                 build_query(it, self.prefs)) for it in order.items]
        self.ui_q.put(("table_set", rows))
        summary = summarize_order(order, self.prefs)
        self.log("🛒 Order: " + summary)

        # ---- 2. confirm ----
        if not self.ask(f"I heard {summary}. Add these to your cart?",
                        use_voice and self._speak_on, yes="✅ Add to cart", no="❌ Cancel"):
            self.talk("Okay, cancelled.")
            self.ui_q.put(("table_set", []))
            self.set_status("Cancelled. Tap the microphone to try again.")
            return

        # ---- 3. add to cart ----
        self.ensure_zepto()
        self.set_status("🛒 Adding items to your cart...")
        results = add_all(
            self.zepto, order, self.prefs, log=self.log,
            on_start=lambda i, q: self.ui_q.put(("table_status", (i, "⏳ Adding..."))),
            on_item=lambda i, r: self.ui_q.put(("table_status", (i, self._status_text(r)))))

        self.set_status("💰 Reading cart total...")
        total = self.zepto.get_cart_total()
        self.ui_q.put(("total", total or "₹ —"))
        self.zepto.screenshot("cart.png")

        added_any = any(r.status in ("added", "partial") for r in results)
        if not added_any:
            self.talk(build_report(results, total, closing=""))
            self.set_status("⚠️ Nothing could be added.")
            return

        # ---- 4a. you pay yourself ----
        if payment != "cod":
            report = build_report(results, total)
            self.log("📋 " + report)
            self.talk(report)
            self.set_status("✅ Done. Check the cart in the browser and pay yourself.")
            return

        # ---- 4b. cash on delivery ----
        self.log("📋 " + build_report(results, total, closing=""))
        self.set_status("💵 Going to checkout and selecting cash on delivery...")
        info = self.zepto.go_to_checkout()
        self.zepto.screenshot("checkout.png")
        if info.total:
            self.ui_q.put(("total", info.total))

        if not info.cod_selected:
            self.talk("I could not select cash on delivery. " + info.message +
                      " Please finish checkout in the browser window.")
            self.set_status("⚠️ Please finish checkout in the browser window.")
            return

        where = f" to {info.address}" if info.address else ""
        question = (f"FINAL CHECK: cash on delivery{where}. Total {info.total or 'unknown'}. "
                    f"Look at the browser first. Place this order now?")
        self.talk("Final check. Cash on delivery" + where + f". Total {info.total or 'unknown'}. "
                  "Please look at the browser, then click the green button if it is right.")
        self.set_status("👀 Final check - waiting for your click")
        # button click only: a misheard voice 'yes' must never place a real order
        if not self.ask(question, False, yes="✅ Yes, place my order", no="❌ No, don't place"):
            self.talk("Okay. I did not place the order. You can finish in the browser.")
            self.set_status("Order NOT placed. Finish in the browser if you want it.")
            return

        self.set_status("📦 Placing your order...")
        res = self.zepto.place_order()
        self.talk(res.message)
        self.set_status("✅ Order placed - cash on delivery." if res.ok
                        else "⚠️ " + res.message)
        self.zepto.screenshot("checkout.png")

    def flow_total(self):
        self.ensure_zepto()
        self.set_status("💰 Reading cart total...")
        total = self.zepto.get_cart_total()
        self.ui_q.put(("total", total or "₹ —"))
        self.talk(f"Your cart total is {total}." if total else "I could not read the cart total.")
        self.set_status("Ready.")

    def _shutdown(self):
        try:
            self.zepto.close()
        finally:
            self.ui_q.put(("quit", None))


if __name__ == "__main__":
    root = tk.Tk()
    App(root)
    root.mainloop()
