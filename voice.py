"""Voice in and voice out.

  record()        - record from the microphone
  transcribe()    - speech -> text (faster-whisper, works on a normal laptop)
  speak()         - text -> speech (Windows built-in voice, offline)
  listen_yes_no() - ask by voice: returns True / False / None (unclear)
"""
import re

import pyttsx3
import sounddevice as sd
import soundfile as sf
from faster_whisper import WhisperModel

MODEL_SIZE = "small"   # use "base" if too slow
_model = None

GROCERY_PROMPT = "Grocery order: 2 packets of milk, 1 dozen bananas, 3 bread, 1 kg onions, half dozen eggs, butter, atta, dahi, paneer, rice, tomato."
YESNO_PROMPT = "Yes. No. Haan. Nahi. Okay. Cancel."

YES = {"yes", "yeah", "yep", "yup", "ya", "sure", "ok", "okay", "confirm", "correct",
       "right", "haan", "han", "ha", "theek", "thik", "ji", "हां", "हाँ", "हा", "ठीक", "जी"}
NO = {"no", "nope", "nah", "cancel", "stop", "nahi", "nahin", "na", "mat",
      "नहीं", "नही", "ना", "मत"}


def _load():
    global _model
    if _model is None:
        print(f"Loading Whisper '{MODEL_SIZE}' (first time downloads the model)...")
        _model = WhisperModel(MODEL_SIZE, device="cpu", compute_type="int8")
    return _model


def record(path: str = "order.wav", seconds: int = 6, sr: int = 16000) -> str:
    try:
        import winsound
        winsound.Beep(880, 250)          # beep = start talking NOW
    except Exception:
        pass
    print(f"🎤 Speak now ({seconds}s)...")
    data = sd.rec(int(seconds * sr), samplerate=sr, channels=1, dtype="int16")
    sd.wait()
    sf.write(path, data, sr, subtype="PCM_16")
    return path


def transcribe(audio_path: str, prompt: str = GROCERY_PROMPT) -> str:
    model = _load()
    segments, info = model.transcribe(
        audio_path, beam_size=5, vad_filter=True, initial_prompt=prompt
    )
    text = " ".join(seg.text.strip() for seg in segments).strip()
    print(f"(detected language: {info.language})")
    return text


def speak(text: str):
    """Say the text out loud (and print it)."""
    print("🔊", text)
    try:
        engine = pyttsx3.init()
        engine.setProperty("rate", 170)
        engine.say(text.replace("₹", "rupees "))
        engine.runAndWait()
        engine.stop()
    except Exception as e:
        print(f"(could not speak out loud: {e})")


def interpret_yes_no(text: str):
    """'yes'/'haan' -> True, 'no'/'nahi' -> False, otherwise None."""
    words = set(re.findall(r"[a-z]+|[\u0900-\u097F]+", text.lower()))
    if words & NO:
        return False
    if words & YES:
        return True
    return None


def listen_yes_no(seconds: int = 3, tries: int = 2, path: str = "answer.wav"):
    for _ in range(tries):
        record(path, seconds)
        heard = transcribe(path, prompt=YESNO_PROMPT)
        print("You said:", heard)
        answer = interpret_yes_no(heard)
        if answer is not None:
            return answer
        speak("Sorry, please say yes or no.")
    return None


if __name__ == "__main__":
    import sys
    path = sys.argv[1] if len(sys.argv) > 1 else "test_order.wav"
    print("AI heard:", transcribe(path))
