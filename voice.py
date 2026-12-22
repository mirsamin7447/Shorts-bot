"""
Narration with several voices per video (narrator plus characters).
Order: Kokoro (free, offline, no quota) -> Gemini TTS -> Microsoft Edge -> Google TTS -> espeak.
Each scene names a speaker role: narrator, female, male_brit, young, old or gruff.
"""
import asyncio
import base64
import os
import re
import subprocess
import time
from pathlib import Path

import edge_tts
import requests

# ---- Voice settings ----
# Kokoro voices per role (American = a..., British = b...). Change any name to another Kokoro voice.
KOKORO_VOICES = {
    "narrator": "am_adam",
    "female": "af_sarah",
    "male_brit": "bm_lewis",
    "young": "af_bella",
    "old": "bm_george",
    "gruff": "am_michael",
}
GEMINI_VOICE_POOL = [  # all 30 Gemini TTS prebuilt voices; each character gets one
    "Zephyr", "Puck", "Charon", "Kore", "Fenrir", "Leda", "Orus", "Aoede", "Callirrhoe", "Autonoe",
    "Enceladus", "Iapetus", "Umbriel", "Algieba", "Despina", "Erinome", "Algenib", "Rasalgethi",
    "Laomedeia", "Achernar", "Alnilam", "Schedar", "Gacrux", "Pulcherrima", "Achird",
    "Zubenelgenubi", "Vindemiatrix", "Sadachbia", "Sadaltager", "Sulafat",
]
GEMINI_VOICES = {  # fallback voice per role, used when no character voice is given
    "narrator": "Charon", "female": "Kore", "male_brit": "Puck",
    "young": "Aoede", "old": "Orus", "gruff": "Fenrir",
}
EDGE_VOICES = {  # Microsoft Edge voices, used for English fallback
    "narrator": "en-US-GuyNeural", "female": "en-US-AriaNeural", "male_brit": "en-GB-RyanNeural",
    "young": "en-US-JennyNeural", "old": "en-GB-RyanNeural", "gruff": "en-US-GuyNeural",
}
EDGE_VOICES_HI = {  # Native Hindi/Urdu-friendly Microsoft Edge voices (both male & female)
    "narrator": "hi-IN-MadhurNeural", "female": "hi-IN-SwaraNeural", "male_brit": "hi-IN-MadhurNeural",
    "young": "hi-IN-SwaraNeural", "old": "hi-IN-MadhurNeural", "gruff": "hi-IN-MadhurNeural",
}
GEMINI_TTS_MODELS = ["gemini-3.1-flash-tts-preview", "gemini-2.5-flash-preview-tts"]
STYLE = ("Say like a sharp, curious, energetic science storyteller. Crisp, confident, lively pace "
         "with natural emphasis on surprising numbers and twists. Clear and engaging, never robotic or sleepy")
STYLE_HI = ("Say in natural, energetic everyday Hindustani (a smooth mix of Hindi, simple Urdu, and English "
            "science words) like a sharp, friendly science storyteller. Crisp, confident, lively pace with "
            "natural emphasis on surprising numbers and twists. Clear pronunciation, never robotic")
SPEED = 1.15  # 1.0 = normal speed. 1.15 = snappy Shorts/Reels pace while staying crystal clear
# ------------------------

_kokoro_pipes = {}
_kokoro_failed = False
_gemini_failed = False
_edge_failed = False


def _ok(path: Path) -> bool:
    return path.exists() and path.stat().st_size > 1000


def _kokoro(text: str, path: Path, voice_id: str) -> bool:
    """Kokoro runs locally. Its model is downloaded once per run from Hugging Face."""
    global _kokoro_failed
    if _kokoro_failed:
        return False
    try:
        import numpy as np
        import soundfile as sf
        from kokoro import KPipeline

        lang = "b" if voice_id.startswith("b") else "a"  # b = British, a = American
        if lang not in _kokoro_pipes:
            _kokoro_pipes[lang] = KPipeline(lang_code=lang)
        chunks = [audio for _, _, audio in _kokoro_pipes[lang](text, voice=voice_id, speed=1.0)]
        if not chunks:
            raise RuntimeError("no audio returned")
        wav = path.with_suffix(".wav")
        sf.write(str(wav), np.concatenate(chunks), 24000)
        subprocess.run(
            ["ffmpeg", "-y", "-loglevel", "error", "-i", str(wav), "-ar", "44100", str(path)],
            check=True,
        )
        return _ok(path)
    except Exception as e:
        print("Kokoro failed:", type(e).__name__, str(e)[:200])
        _kokoro_failed = True
        return False


def _pcm_to_mp3(pcm: bytes, rate: int, path: Path) -> None:
    """Raw 16-bit mono PCM -> mp3, trimming silence at both ends."""
    trim = ("silenceremove=start_periods=1:start_threshold=-48dB:start_silence=0.03,"
            "areverse,"
            "silenceremove=start_periods=1:start_threshold=-48dB:start_silence=0.03,"
            "areverse")
    subprocess.run(
        ["ffmpeg", "-y", "-loglevel", "error", "-f", "s16le", "-ar", str(rate), "-ac", "1",
         "-i", "-", "-af", trim, "-ar", "44100", str(path)],
        input=pcm, check=True,
    )


def _gemini(text: str, path: Path, role: str, voice_name: str = None, lang: str = "en") -> bool:
    global _gemini_failed
    key = os.environ.get("GEMINI_API_KEY")
    if not key or _gemini_failed:
        return False
    style = STYLE_HI if lang == "hi" else STYLE
    body = {
        "contents": [{"parts": [{"text": f"{style}: {text}"}]}],
        "generationConfig": {
            "responseModalities": ["AUDIO"],
            "speechConfig": {"voiceConfig": {"prebuiltVoiceConfig": {
                "voiceName": voice_name or GEMINI_VOICES.get(role, GEMINI_VOICES["narrator"])}}},
        },
    }
    for model in GEMINI_TTS_MODELS:
        for attempt in range(3):
            try:
                r = requests.post(
                    f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
                    headers={"x-goog-api-key": key, "Content-Type": "application/json"},
                    json=body, timeout=120,
                )
            except requests.RequestException as e:
                print(f"Gemini TTS {model}: network error {type(e).__name__}")
                time.sleep(5)
                continue
            if r.ok:
                try:
                    part = r.json()["candidates"][0]["content"]["parts"][0]["inlineData"]
                    pcm = base64.b64decode(part["data"])
                    m = re.search(r"rate=(\d+)", part.get("mimeType", ""))
                    _pcm_to_mp3(pcm, int(m.group(1)) if m else 24000, path)
                    if _ok(path):
                        time.sleep(1.5)  # stay under free-tier rate limits
                        return True
                except Exception as e:
                    print(f"Gemini TTS {model}: bad audio ({type(e).__name__})")
                break  # next model
            print(f"Gemini TTS {model}: HTTP {r.status_code}")
            if r.status_code in (429, 500, 503):
                time.sleep(15 * (attempt + 1))
                continue
            break  # 400/403/404: try next model
    _gemini_failed = True
    return False


async def _edge(text: str, path: Path, voice: str) -> None:
    await edge_tts.Communicate(text, voice, rate="+10%").save(str(path))


def _make_voice_raw(text: str, path: Path, role: str, voice_name: str = None, lang: str = "en") -> None:
    global _edge_failed
    if _gemini(text, path, role, voice_name, lang=lang):  # Gemini voices first (supports EN + HI/UR/EN mix)
        return
    if lang == "en" and _kokoro(text, path, KOKORO_VOICES.get(role, KOKORO_VOICES["narrator"])):
        return
    if not _edge_failed:
        errors = []
        edge_map = EDGE_VOICES_HI if lang == "hi" else EDGE_VOICES
        edge_default = edge_map["narrator"]
        try:
            asyncio.run(_edge(text, path, edge_map.get(role, edge_default)))
            if _ok(path):
                return
        except Exception as e:
            errors.append(type(e).__name__)
        _edge_failed = True
        print("Edge TTS failed:", errors)
    try:
        from gtts import gTTS

        gTTS(text, lang="hi" if lang == "hi" else "en").save(str(path))
        if _ok(path):
            return
    except Exception as e:
        print("Google TTS failed:", type(e).__name__, e)
    wav = path.with_suffix(".wav")
    espeak_cmd = ["espeak-ng", "-s", "155", "-w", str(wav)]
    if lang == "hi":
        espeak_cmd += ["-v", "hi"]
    espeak_cmd.append(text)
    subprocess.run(espeak_cmd, check=True)
    subprocess.run(
        ["ffmpeg", "-y", "-loglevel", "error", "-i", str(wav), str(path)], check=True
    )


def make_voice(text: str, path: Path, role: str = "narrator", voice_name: str = None, lang: str = "en") -> None:
    """Create the narration for one scene. lang='hi' uses native Hindi/Hindustani voices."""
    _make_voice_raw(text, path, role, voice_name, lang=lang)
    fast = path.with_name(path.stem + "_fast.mp3")
    subprocess.run(
        ["ffmpeg", "-y", "-loglevel", "error", "-i", str(path),
         "-af", f"atempo={SPEED}", "-ar", "44100", str(fast)],
        check=True,
    )
    fast.replace(path)
