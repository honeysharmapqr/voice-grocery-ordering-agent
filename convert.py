"""Convert any audio file to a proper 16 kHz mono WAV (what Qwen2-Audio expects).

FIX: the old version only relabelled the sample rate, so audio that was
44.1/48 kHz or stereo came out sped-up/garbled. This actually resamples.
"""
import sys

import librosa
import soundfile as sf


def to_16k_mono(input_file: str, output_file: str) -> str:
    audio, _ = librosa.load(input_file, sr=16000, mono=True)  # resamples + downmixes
    sf.write(output_file, audio, 16000, subtype="PCM_16")
    return output_file


if __name__ == "__main__":
    src = sys.argv[1] if len(sys.argv) > 1 else "test_order.wav"
    dst = sys.argv[2] if len(sys.argv) > 2 else "clean_order.wav"
    print(f"Converting {src} -> {dst} ...")
    to_16k_mono(src, dst)
    print(f"✅ Created {dst} (16 kHz, mono, 16-bit PCM)")
