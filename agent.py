"""Terminal voice order.

  python agent.py              (speak your order)
  python agent.py my_order.wav (use a recording)
"""
import sys

from convert import to_16k_mono
from core import add_all, build_report, load_prefs, parse_order, summarize_order
from voice import listen_yes_no, record, speak, transcribe
from zepto_client import ZeptoClient


def main():
    wav = to_16k_mono(sys.argv[1], "clean_order.wav") if len(sys.argv) > 1 \
        else record("order.wav", seconds=6)

    transcript = transcribe(wav)
    print(f"\n🗣️  Heard: {transcript}")

    order = parse_order(transcript)
    if not order.items:
        speak("I could not find any items. Please try again.")
        return

    prefs = load_prefs()
    summary = summarize_order(order, prefs)
    print("\n🛒 Parsed order:", summary)

    speak(f"I heard {summary}. Shall I add these to your cart? Say yes or no.")
    answer = listen_yes_no()
    if answer is None:
        answer = input("Could not understand. Add to cart? [y/N] ").strip().lower() == "y"
    if not answer:
        speak("Okay, cancelled.")
        return

    zepto = ZeptoClient().start()
    try:
        results = add_all(zepto, order, prefs)
        total = zepto.get_cart_total()
        report = build_report(results, total)
        speak(report)
        print("📸 Screenshot:", zepto.screenshot("cart.png"))
        input("\nCheck the cart in the browser and pay yourself. Press Enter to close...")
    finally:
        zepto.close()


if __name__ == "__main__":
    main()
