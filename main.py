"""
Fully automatic Cosmic Bites Reels/Shorts bot (factual bite-sized space & Earth videos, or series).
One run = one sub-30s Reel: hook script -> voiceover -> vertical-aware stock footage ->
unique frame-0 cover hook card + kinetic captions + progress bar -> warm cosmic ambient mix.
The finished video, title, description and hashtags are saved in out/. The workflow then
publishes them as a GitHub Release and pings a Make.com webhook that uploads them.
Needs ffmpeg. Secrets come from environment variables (see SETUP.md).
"""
import json
import os
import random
import re
import subprocess
import textwrap
from datetime import datetime, timezone
from pathlib import Path

import requests

from voice import GEMINI_VOICE_POOL, make_voice

# ---- Settings you can change ----
NICHE = (
    "mind-bending, verified space, planet, and Earth science facts: "
    "stars, black holes, extreme planets, cosmic scale, and surprising wonders of Earth"
)
SERIES_ON = False  # True runs the fictional episode series; False makes factual reels
CHANNEL = "COSMIC BITES"  # subtle brand pill shown near the top of every video
MODELS = ["gemini-3.5-flash", "gemini-3.8-flash", "gemini-3.6-flash", "gemini-3.1-flash-lite"]  # tried in order
FONT = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"
FORMATS = [  # rotated on every daily run so the feed stays fresh
    "a jaw-dropping scale comparison between something in space and an everyday object",
    "a common myth about space or Earth that school got wrong, busted clearly",
    "a 'what would happen if' survival or physics fact about another planet or star",
    "extreme cosmic weather or bizarre physics (like diamond rain, supersonic winds, or time dilation)",
    "a crisp head-to-head comparison between Earth and another planet or moon",
    "a surprising, little-known fact about Earth seen from space",
]
# Language mode:
#   "alternate" = rotates between English ("en") and Urdu+Hindi+English mix ("mix") automatically
#   "mix"       = Urdu + Hindi + English mix with Romanized Hinglish captions every run
#   "en"        = English only
LANG_MODE = os.environ.get("LANG_MODE", "alternate").strip().lower()
# Optional per-UTC-hour format overrides. Hours not listed use random.choice(FORMATS).
SLOT_FORMATS = {}
# Optional per-UTC-hour narrator override for English runs. Mix runs alternate male/female automatically.
NARRATOR_BY_SLOT = {2: "female", 8: "narrator", 14: "narrator"}
# Hashtags: every video gets 2-3 tags about its own story, plus these general ones.
GENERAL_HASHTAGS = ["space", "universe", "astronomy"]
GENERAL_HASHTAGS_MIX = ["spacefacts", "hindifacts", "astronomy"]
MAX_HASHTAGS = 5  # #Shorts counts toward this limit
VIDEO_W, VIDEO_H = 720, 1280  # 720x1280 keeps files under Make.com's 5 MB limit.
MAX_BYTES = 4_700_000  # Make.com's free plan accepts files up to 5 MB
MAX_DURATION = 28.5  # strict safety cap so every finished Reel/Short stays under 30 seconds
HOOK_CARD_SECS = 1.6  # unique cover headline shown on frame 0 through 1.6s of scene 0

# Brand palette matching the Cosmic Bites planet-bite logo
ACCENT_CYAN = "0x38BDF8"
ACCENT_GOLD = "0xFFD54A"
CARD_NAVY = "0x070B19"

IMPACT_WORDS = {
    "ACTUAL", "ACTUALLY", "NEVER", "FASTEST", "BIGGEST", "SMALLEST", "HOTTEST",
    "COLDEST", "OLDEST", "YOUNGEST", "DEAD", "KILL", "KILLS", "SURVIVE", "DISAPPEAR",
    "EXPLODE", "DIAMOND", "DIAMONDS", "GRAVITY", "TIME", "LIGHT", "SPEED", "SPACE",
    "EARTH", "SUN", "MOON", "MARS", "SATURN", "JUPITER", "VENUS", "MERCURY", "PLUTO",
    "BLACK", "HOLE", "HOLES", "STAR", "STARS", "GALAXY", "OCEAN", "OCEANS", "WATER",
    "BLUE", "WHITE", "RAIN", "RAINS", "WRONG", "MYTH", "SECRET", "HIDDEN", "FIRST",
    "LAST", "IMPOSSIBLE", "SILENT", "GLOW", "SHADOW", "FREEZE", "MELT", "CRUSH",
    # Hinglish / Urdu science & hook impact words
    "SURAJ", "ZAMEEN", "DHARTI", "AASMAN", "KHALA", "WAQT", "ROSHNI", "RAAZ",
    "ASLI", "NAHI", "HAQEEQAT", "SAMUNDAR", "SITARE", "CHAAND", "DUNIYA",
    "NEELA", "PEELA", "SAFED", "BARISH", "RAFTAAR", "KHATARNAAK", "SACH",
}
BANNED_HOOK_PREFIXES = (
    "do you know",
    "did you know",
    "let's find out",
    "lets find out",
    "have you ever wondered",
    "in this video",
    "today we",
    "welcome",
    "imagine",
    "kya aapko pata hai",
    "kya aap jaante hain",
    "kya aap jante hain",
    "kya aapko pata",
    "kya aap jaante",
    "kya aap jante",
    "aaj hum",
    "is video mein",
)
NON_LATIN_RE = re.compile(r"[\u0600-\u06FF\u0750-\u077F\u08A0-\u08FF\u0900-\u097F\uFB50-\uFDFF\uFE70-\uFEFF]")
# ----------------------------------

WORK = Path("work")
WORK.mkdir(exist_ok=True)
HISTORY = Path("history.json")
SERIES_BIBLE = Path("series_bible.json")  # the 30-episode series; episodes are written in order


def ask_ai(prompt: str) -> str:
    """Free Gemini API. Tries each model in MODELS until one works."""
    last = ""
    for model in MODELS:
        r = requests.post(
            f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
            headers={"x-goog-api-key": os.environ["GEMINI_API_KEY"],
                     "Content-Type": "application/json"},
            json={"contents": [{"parts": [{"text": prompt}]}],
                  "generationConfig": {"responseMimeType": "application/json"}},
            timeout=120,
        )
        if r.ok:
            return r.json()["candidates"][0]["content"]["parts"][0]["text"].strip()
        last = f"{model}: {r.status_code} {r.text[:200]}"
    raise RuntimeError(f"All Gemini models failed. Last error: {last}")


def pick_format() -> str:
    slot = SLOT_FORMATS.get(datetime.now(timezone.utc).hour)
    return slot or random.choice(FORMATS)


def clean_tag(word: str) -> str:
    """Turn a phrase into a hashtag body: letters and digits only, e.g. 'dark forest' -> 'darkforest'."""
    return re.sub(r"[^A-Za-z0-9]", "", word)


def pick_lang(history: list) -> str:
    """Resolve 'en' vs 'mix' (Urdu + Hindi + English) for this run."""
    if LANG_MODE in ("en", "english"):
        return "en"
    if LANG_MODE in ("mix", "hi", "hindi", "hinglish", "urdu"):
        return "mix"
    # "alternate": flip cleanly every run (even if scheduled 2x/day or 1x/day)
    last_lang = next((h.get("lang") for h in reversed(history) if h.get("lang") in ("en", "mix")), None)
    if last_lang:
        return "en" if last_lang == "mix" else "mix"
    return "mix"  # start immediately with the new Urdu/Hindi/English mix reel


def pick_voice_role(lang: str, history: list) -> str:
    """Alternate male ('narrator') and female ('female') voices cleanly so both are used."""
    if lang == "mix":
        last_mix_role = next(
            (h.get("voice_role") for h in reversed(history) if h.get("lang") == "mix" and h.get("voice_role") in ("narrator", "female")),
            None,
        )
        if last_mix_role:
            return "female" if last_mix_role == "narrator" else "narrator"
        return "narrator"
    return NARRATOR_BY_SLOT.get(datetime.now(timezone.utc).hour, "narrator")


def _clean_markdown(text: str) -> str:
    """Strip stray Markdown emphasis markers and normalize whitespace."""
    cleaned = (text or "").replace("**", "").replace("__", "").replace("`", "")
    cleaned = re.sub(r"[ \t]+", " ", cleaned)
    return cleaned.strip()


def _clean_title_text(raw_title: str) -> str:
    """Sanitize generated video titles (strip leading '/', markdown '**', #Shorts, trailing period)."""
    t = _clean_markdown(raw_title)
    t = t.lstrip("/").strip()
    t = re.sub(r"\s*#shorts\b", "", t, flags=re.I).strip()
    t = re.sub(r"\s+", " ", t).strip()
    if t.endswith(".") and not t.endswith("..."):
        t = t[:-1].rstrip()
    return t


def build_hashtags(script: dict, lang: str = "en", final_tag: str = "#Shorts") -> list:
    """2-3 story hashtags from the script, then general ones, capped at MAX_HASHTAGS, no duplicates."""
    topic = [clean_tag(t) for t in script.get("hashtags", []) if clean_tag(t)]
    if not topic:  # fallback for scripts without a hashtags list
        topic = [clean_tag(t) for t in script.get("tags", []) if clean_tag(t)][:3]
    general = GENERAL_HASHTAGS_MIX if lang == "mix" else GENERAL_HASHTAGS
    tags = []
    for t in topic[:3] + general:
        if t.lower() not in [x.lower() for x in tags]:
            tags.append(t)
    limit = MAX_HASHTAGS - 1 if final_tag else MAX_HASHTAGS
    result = [f"#{t}" for t in tags[:limit]]
    if final_tag:
        result.append(final_tag)
    return result


def _clean_hook(raw_hook: str, fallback_title: str) -> str:
    """Normalize a Reel cover headline and strip tired filler prefixes."""
    hook = re.sub(r"#\S+", "", (raw_hook or "").strip())
    hook = re.sub(r"\s+", " ", hook).strip(" .,!:-?")
    low = hook.lower()
    for p in BANNED_HOOK_PREFIXES:
        if low.startswith(p):
            hook = hook[len(p):].lstrip(" :,.-!?")
            low = hook.lower()
    if len(hook.split()) < 2:
        cleaned_title = re.sub(r"#\S+", "", (fallback_title or "").strip())
        hook = " ".join(cleaned_title.split()[:6]).strip(" .,!:-?")
    words = hook.split()
    if len(words) > 7:
        hook = " ".join(words[:7])
    return hook.upper() if hook else "SPACE FACT"


def _clean_label(raw_label: str) -> str:
    label = re.sub(r"[^A-Za-z0-9 &'-]", "", (raw_label or "").strip())
    label = re.sub(r"\s+", " ", label).strip().upper()
    if not label or len(label) > 18:
        return "SPACE FACT"
    return label


def series_position(history: list):
    """Returns (episode number, last episode summary, bible) while the series runs, else None."""
    if not SERIES_ON or not SERIES_BIBLE.exists():
        return None
    bible = json.loads(SERIES_BIBLE.read_text(encoding="utf-8"))
    done = [h for h in history if "episode" in h]
    n = len(done) + 1
    if n > bible["episodes"]:
        return None  # series finished: fall back to normal stories
    last = done[-1].get("summary", "") if done else "This is the first episode."
    return n, last, bible


def generate_script(history: list, lang: str = "en") -> dict:
    used = [h["topic"] for h in history[-60:]]
    fmt = pick_format()
    series = series_position(history)
    if series:
        n, last_summary, bible = series
        beat = bible["beats"][n - 1]
        prompt = (
            f"You write episodes of a continuing YouTube Shorts series.\n"
            f"SERIES BIBLE: {json.dumps(bible, ensure_ascii=False)}\n\n"
            f"This is episode {n} of {bible['episodes']}.\n"
            f"Story beat for this episode: {beat}\n"
            f"Previous episode summary: {last_summary}\n\n"
            "Write the episode as a tight scene with 2-4 characters in the same room who talk to each other. "
            "Keep the characters consistent with the bible. Length: 20-26 seconds, strictly under 65 spoken words. "
            "Open immediately on action, advance to the beat, end on a cliffhanger unless final episode. "
            "Finish with a choice for viewers, e.g. 'Comment A if we run, B if we answer.' "
            "Do not say follow or subscribe. This is fiction.\n\n"
            "Return ONLY JSON with keys:\n"
            '"topic" (short episode name), "title" (under 50 chars, starting with "Ep N:"), '
            '"hook" (3-5 word dramatic cover headline, uppercase-friendly), '
            '"label" (1-2 word tag like "EPISODE N"), '
            '"summary" (1-2 sentences of what happens, for the next episode), '
            '"description" (2 sentences, saying it is a fictional story and what happens), '
            '"question" (one short comment prompt), '
            '"tags" (6-8 keywords, no # symbol), '
            '"hashtags" (2-3 hashtags, no # symbol), '
            '"scenes": list of 5-8 objects {"speaker": narrator, female, male_brit, young, old or gruff, '
            '"text": words spoken, "visual": 2-3 word stock-video search that matches the scene, '
            '"visual_alt": one simple backup word}.'
        )
        raw = ask_ai(prompt)
        raw = re.sub(r"^```(?:json)?|```$", "", raw, flags=re.M).strip()
        data = json.loads(raw)
        assert 4 <= len(data["scenes"]) <= 10, "unexpected scene count"
        data["episode"] = n
        data["hook"] = _clean_hook(data.get("hook", ""), data.get("title", ""))
        data["label"] = _clean_label(data.get("label", f"EPISODE {n}"))
        return data

    if lang == "mix":
        prompt = (
            f"You write ultra-tight, high-retention Instagram Reels and YouTube Shorts about {NICHE}.\n"
            f"Format for this video: {fmt}\n"
            f"Pick a fresh, scroll-stopping topic. Do NOT reuse these topics: {used}\n\n"
            "LANGUAGE (CRITICAL): Write in natural, everyday conversational HINDUSTANI — a smooth, authentic mix of "
            "Hindi, simple Urdu words (like khala, waqt, raaz, haqeeqat, duniya, roshni, samundar, asli), "
            "and natural English science terms (like Sun, Mars, black hole, gravity, atmosphere, galaxy, light year, ocean, space). "
            "It must sound completely natural to Indian and Pakistani young viewers — never stiff textbook Hindi or heavy literary Urdu.\n\n"
            "TWO TEXT FIELDS PER SCENE (CRITICAL):\n"
            '- "text": **100% Roman/English letters ONLY (A-Z, 0-9, basic punctuation)**. Zero Devanagari or Urdu script! '
            'Example: "Suraj asli mein peela nahi hota. Space se yeh bilkul white chamakta hai."\n'
            '- "tts_text": Same exact sentence written so a Hindi/Indian voice pronounces it naturally — '
            "use Devanagari script for Hindi/Urdu words and keep English science words in English letters! "
            'Example: "सूरज असली में पीला नहीं होता। Space से यह बिल्कुल white चमकता है।"\n\n'
            "TARGET LENGTH: 20 to 25 seconds when read briskly — strictly 50 to 62 spoken words TOTAL across all scenes.\n"
            "Never exceed 62 words! This video MUST finish under 30 seconds.\n\n"
            "STRUCTURE (5 to 7 fast scenes):\n"
            "1. HOOK (scene 0, 5-9 words): Open IMMEDIATELY with a bold claim, myth-buster, or striking number. "
            "FORBIDDEN openings: 'Kya aapko pata hai', 'Kya aap jaante hain', 'Do you know', 'Did you know', "
            "'Aaj hum', 'Is video mein', 'Imagine', 'Welcome'. "
            "Good examples: 'Suraj asli mein peela nahi hota.' / 'Mars par sunset neela hota hai.' / "
            "'Saturn ke rings dinosaurs se bhi naye hain.'\n"
            "2. ESCALATION (3-5 scenes, 7-11 words each): Build curiosity fast with real verified numbers or comparisons.\n"
            "3. PAYOFF (last scene, 6-10 words): Crisp twist or takeaway people want to send to a friend. "
            "Do NOT say follow, like, or subscribe inside the spoken script.\n\n"
            "ACCURACY RULE: Only real, verified science facts. Never invent statistics or dates.\n\n"
            "Return ONLY JSON with keys:\n"
            '"topic" (short English topic name for history deduplication), '
            '"title" (bold Romanized Hinglish/Urdu/English title under 50 chars, NO #Shorts, NO Devanagari/Urdu script), '
            '"hook" (3-6 Romanized words for cover headline, e.g. "SURAJ PEELA NAHI HOTA", "MARS PAR SUNSET NEELA"), '
            '"label" (1-2 Romanized uppercase words, e.g. "SPACE RAAZ", "SPACE FACT", "EARTH FACT"), '
            '"description" (1-2 crisp Romanized sentences blending Hindi, Urdu, and English with search keywords), '
            '"question" (one short fun Romanized comment question, e.g. "Kya aap Mars par 1 saal reh sakte hain?"), '
            '"tags" (6-8 keywords in English letters, no # symbol), '
            '"hashtags" (2-3 specific topic hashtags in English letters, single words, no # symbol, e.g. "mars", "saturnrings"), '
            '"scenes": list of 5-7 objects {"speaker": "narrator", "text": "Roman letters ONLY", "tts_text": "Devanagari Hindi/Urdu + English science words", '
            '"visual": "2-3 word English stock-video query matching the fact", "visual_alt": "1-2 word English backup space/Earth query"}.'
        )
    else:
        prompt = (
            f"You write ultra-tight, high-retention Instagram Reels and YouTube Shorts about {NICHE}.\n"
            f"Format for this video: {fmt}\n"
            f"Pick a fresh, scroll-stopping topic. Do NOT reuse these topics: {used}\n\n"
            "TARGET LENGTH: 20 to 25 seconds when read briskly — strictly 50 to 64 spoken words TOTAL across all scenes.\n"
            "Never exceed 64 words! This video MUST finish under 30 seconds.\n\n"
            "STYLE & VOICE: crisp, vivid, curious, conversational — like explaining something wild to a smart friend. "
            "Simple everyday words, short punchy sentences, real verified numbers and relatable scale comparisons. "
            "NO filler, NO fluff, NO textbook phrasing, NO fictional characters or dialogue.\n\n"
            "STRUCTURE (5 to 7 fast scenes):\n"
            "1. HOOK (scene 0, 5-9 words): Open IMMEDIATELY with a bold claim, surprising contrast, myth-buster, "
            "or striking number. FORBIDDEN opening phrases: 'Do you know', 'Did you know', 'Let's find out', "
            "'Have you ever wondered', 'Imagine', 'Welcome', 'In this video', 'Today'. "
            "Good examples: 'The Sun is not actually yellow.' / 'Mars sunsets glow bright blue.' / "
            "'Saturn's rings are younger than dinosaurs.' / 'We have barely seen Earth's deepest ocean.'\n"
            "2. ESCALATION (3-5 scenes, 7-11 words each): Build curiosity fast — one vivid verified fact, "
            "number, or visual comparison per scene so viewers keep watching every 2-3 seconds.\n"
            "3. PAYOFF (last scene, 6-10 words): Land a crisp twist or mind-bending takeaway people want to send to a friend. "
            "Do NOT say follow, like, or subscribe inside the spoken script.\n\n"
            "ACCURACY RULE: State only real, verified science facts. Never invent statistics or dates.\n\n"
            "Return ONLY JSON with keys:\n"
            '"topic" (short story name), '
            '"title" (bold curiosity-driven title, under 50 chars, NO #Shorts, NO "Do you know"), '
            '"hook" (3-6 punchy words for the unique cover thumbnail headline, e.g. "MARS SUNSETS ARE BLUE", '
            '"THE SUN IS NOT YELLOW", "IT RAINS DIAMONDS HERE"), '
            '"label" (1-2 word category eyebrow, e.g. "SPACE FACT", "EARTH FACT", "COSMIC MYTH", "PLANET FACT"), '
            '"description" (1-2 crisp plain sentences with natural search keywords like space, planet name, Earth), '
            '"question" (one short, fun question viewers will answer in comments, e.g. "Would you live on Mars for a year?"), '
            '"tags" (6-8 keywords, no # symbol), '
            '"hashtags" (2-3 specific topic hashtags, single words, no # symbol, e.g. "mars", "saturnrings"), '
            '"scenes": list of 5-7 objects {"speaker": "narrator", "text": spoken words, '
            '"visual": specific 2-3 word stock-video query matching the exact words (e.g. "mars surface dust", '
            '"saturn rings space", "sun solar flare", "deep ocean underwater", "earth orbit night", "nebula stars"), '
            '"visual_alt": 1-2 simple backup space/Earth words such as "galaxy" or "earth space"}.'
        )
    raw = ask_ai(prompt)
    raw = re.sub(r"^```(?:json)?|```$", "", raw, flags=re.M).strip()
    data = json.loads(raw)
    assert 4 <= len(data["scenes"]) <= 10, "unexpected scene count"
    if lang == "mix":
        for field in ("title", "hook", "label"):
            if NON_LATIN_RE.search(data.get(field, "")):
                raise ValueError(f"Non-Latin script leaked into caption field '{field}': {data.get(field)}")
        for idx, s in enumerate(data["scenes"]):
            if NON_LATIN_RE.search(s.get("text", "")):
                raise ValueError(f"Non-Latin script leaked into scene {idx} caption text")
    data["hook"] = _clean_hook(data.get("hook", ""), data.get("title", ""))
    data["label"] = _clean_label(data.get("label", "SPACE RAAZ" if lang == "mix" else "SPACE FACT"))
    return data


CAST_PINS = {"narrator": "Puck", "female": "Zephyr"}  # light, bright voices; other speakers get random voices


def build_cast(script: dict, history: list) -> dict:
    """Give each speaker a Gemini voice. Speakers keep the same voice across episodes of a series."""
    cast = {}
    for h in reversed(history):
        if "cast" in h:
            cast = dict(h["cast"])
            break
    speakers = sorted({s.get("speaker", "narrator") for s in script["scenes"]})
    pool = [v for v in GEMINI_VOICE_POOL if v not in cast.values()]
    random.shuffle(pool)
    for sp in speakers:
        if sp not in cast:
            pinned = CAST_PINS.get(sp)
            if pinned and pinned not in cast.values():
                cast[sp] = pinned
            elif pool:
                cast[sp] = pool.pop()
    return cast


def duration(path: Path) -> float:
    out = subprocess.check_output(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration",
         "-of", "csv=p=0", str(path)]
    )
    return float(out)


_used_clips: set = set()


def _pick_video_variant(hit: dict):
    """Pick the sharpest variant up to 1080p/2100px wide, returning (url, width, height)."""
    for size in ("large", "medium", "small"):
        v = hit.get("videos", {}).get(size, {})
        w = int(v.get("width") or 0)
        h = int(v.get("height") or 0)
        if v.get("url") and w <= 2100:
            return v["url"], w, h
    return None, 0, 0


def _clip_sort_key(hit: dict, min_dur: float):
    """Prefer clips that are long enough AND closer to vertical 9:16 (less cropping/blur)."""
    dur_short = hit.get("duration", 0) < min_dur
    _, w, h = _pick_video_variant(hit)
    is_vertical_or_square = 0 if (h > 0 and w > 0 and h >= w * 0.9) else 1
    return (dur_short, is_vertical_or_square, random.random())


def get_clip(query: str, dest: Path, min_dur: float = 0.0) -> bool:
    r = requests.get(
        "https://pixabay.com/api/videos/",
        params={"key": os.environ["PIXABAY_API_KEY"], "q": query,
                "per_page": 30, "safesearch": "true"},
        timeout=30,
    )
    r.raise_for_status()
    hits = r.json().get("hits", [])
    hits.sort(key=lambda h: _clip_sort_key(h, min_dur))
    for h in hits:
        if h["id"] in _used_clips:
            continue
        url, _, _ = _pick_video_variant(h)
        if url:
            dest.write_bytes(requests.get(url, timeout=120).content)
            _used_clips.add(h["id"])
            return True
    return False


def hook_card_filters(hook: str, label: str, length: float) -> str:
    """Unique, scroll-stopping cover headline rendered on frame 0 through 1.6s of scene 0.
    Positioned in the centered 4:5/3:4 safe zone so Instagram's profile grid displays the exact topic
    instead of generic 'DO YOU KNOW' text."""
    end = min(HOOK_CARD_SECS, length)
    lines = textwrap.wrap(hook.upper(), width=15)[:3] or ["SPACE FACT"]
    label_text = label.upper()

    line_h = 64
    card_pad_top = 74  # room for eyebrow category label
    card_pad_bottom = 34
    card_h = card_pad_top + len(lines) * line_h + card_pad_bottom
    card_x = 46
    card_w = VIDEO_W - card_x * 2
    card_y = int(VIDEO_H * 0.48 - card_h / 2)
    en = f"enable='between(t,0,{end:.2f})'"

    parts = [
        # Dark cosmic card backing
        f"drawbox=x={card_x}:y={card_y}:w={card_w}:h={card_h}:color={CARD_NAVY}@0.82:t=fill:{en}",
        # Gold top bar + cyan bottom bar matching the Cosmic Bites planet-bite logo
        f"drawbox=x={card_x}:y={card_y}:w={card_w}:h=6:color={ACCENT_GOLD}@1.0:t=fill:{en}",
        f"drawbox=x={card_x}:y={card_y + card_h - 5}:w={card_w}:h=5:color={ACCENT_CYAN}@1.0:t=fill:{en}",
    ]

    lbl_file = WORK / "hook_label.txt"
    lbl_file.write_text(label_text, encoding="utf-8")
    parts.append(
        f"drawtext=fontfile={FONT}:textfile={lbl_file}:expansion=none:fontsize=22:"
        f"
