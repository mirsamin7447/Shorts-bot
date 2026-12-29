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
YT_CHANNEL_NAME = "cosmicbiteshub"
IG_CHANNEL_NAME = "cosmicbiteshub"
FB_CHANNEL_NAME = "cosmic bites"
MODELS = ["gemini-3.5-flash", "gemini-3.8-flash", "gemini-3.6-flash", "gemini-3.1-flash-lite"]  # tried in order
FONT = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"
FORMATS = [  # rotated on every daily run so the feed stays fresh
    "a jaw-dropping scale comparison between something in space and an everyday object",
    "a common myth about space or Earth that school got wrong, busted clearly",
    "a 'what would happen if' survival or physics fact about another planet or star",
    "extreme cosmic weather or bizarre physics (like diamond rain, supersonic winds, or time dilation)",
    "a crisp head-to-head comparison between Earth and another planet or moon",
    "a surprising, little-known fact about Earth seen from space",
    "a mind-bending fact about time, gravity, or the speed of light that feels like sci-fi",
    "a newly discovered exoplanet, black hole, or deep-space object observed by NASA or James Webb",
    "how your body, voice, or everyday objects would behave in space or on another planet",
    "a shocking 'how long would it take' travel fact about reaching another planet, star, or galaxy",
    "an incredible real space mission record or discovery by NASA, ISRO, or Voyager",
    "a hidden illusion in space or the sky (color, sound, shadows, or sunrise/sunset tricks)",
    "a crazy cosmic number or distance explained so simply anyone can picture it",
    "a dramatic cosmic event from the past or billions of years in the future",
    "a bizarre moon in our solar system (like Europa, Titan, Enceladus, or Io) stranger than any planet",
    "a surprising connection between your body or everyday life on Earth and ancient stars or cosmic dust",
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
MAX_DURATION = 28.5  # strict safety cap under 30s without rushing the voiceover
HOOK_CARD_SECS = 1.6  # kept for legacy mode when MINIMAL_STYLE=False
MINIMAL_STYLE = True  # clean full-bleed visuals + sleek captions (no heavy box/progress bar)
USE_NASA_VISUALS = True  # free NASA/JWST/Hubble imagery (no login, no API key)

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
    reserved = {"#shorts", "#reels"}
    topic = [clean_tag(t) for t in script.get("hashtags", []) if clean_tag(t)]
    if not topic:  # fallback for scripts without a hashtags list
        topic = [clean_tag(t) for t in script.get("tags", []) if clean_tag(t)][:3]
    general = GENERAL_HASHTAGS_MIX if lang == "mix" else GENERAL_HASHTAGS
    tags = []
    for t in topic[:3] + general:
        if t.lower() not in {x.lower() for x in tags} and f"#{t}".lower() not in reserved:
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


def _norm_text(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (text or "").lower()).strip()


def _is_duplicate(topic: str, title: str, history: list) -> bool:
    """Return True if topic or title matches or heavily overlaps any past entry in history."""
    nt, nl = _norm_text(topic), _norm_text(title)
    seen_topics = {_norm_text(h.get("topic", "")) for h in history if h.get("topic")}
    seen_titles = {_norm_text(h.get("title", "")) for h in history if h.get("title")}
    if (nt and nt in seen_topics) or (nl and nl in seen_titles):
        return True
    t_words = set(nt.split())
    for old in seen_topics:
        o_words = set(old.split())
        if len(t_words) >= 3 and len(o_words) >= 3:
            overlap = len(t_words & o_words) / max(len(t_words | o_words), 1)
            if overlap >= 0.7:
                return True
    return False


def generate_script(history: list, lang: str = "en") -> dict:
    used = [h["topic"] for h in history if h.get("topic")]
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
    rejected = []
    data = None
    for attempt in range(1, 4):
        attempt_prompt = prompt
        if rejected:
            attempt_prompt += (
                f"\n\nCRITICAL RETRY: Do NOT use or paraphrase these already-covered topics/titles: {rejected}. "
                "Pick a completely different space or Earth fact."
            )
        raw = ask_ai(attempt_prompt)
        raw = re.sub(r"^```(?:json)?|```$", "", raw, flags=re.M).strip()
        candidate = json.loads(raw)
        assert 4 <= len(candidate["scenes"]) <= 10, "unexpected scene count"
        cand_topic = candidate.get("topic", "")
        cand_title = _clean_title_text(candidate.get("title", ""))
        if _is_duplicate(cand_topic, cand_title, history):
            print(f"Attempt {attempt} produced duplicate topic/title ({cand_topic!r} / {cand_title!r}); retrying...")
            rejected.append(f"{cand_topic} / {cand_title}")
            continue
        data = candidate
        break
    if data is None:
        raise RuntimeError(f"Gemini kept repeating past topics after 3 attempts: {rejected}")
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
_used_nasa: set = set()


def get_nasa_image(query: str, dest: Path) -> bool:
    """Fetch a high-res public-domain space image from NASA (free, no login, no API key)."""
    try:
        r = requests.get(
            "https://images-api.nasa.gov/search",
            params={"q": query, "media_type": "image", "page_size": 20},
            headers={"User-Agent": "cosmic-bites-bot"},
            timeout=25,
        )
        r.raise_for_status()
        items = r.json().get("collection", {}).get("items", [])
    except Exception as e:
        print(f"NASA search failed for {query!r}: {e}")
        return False

    random.shuffle(items)
    for item in items:
        data = (item.get("data") or [{}])[0]
        nid = data.get("nasa_id")
        links = item.get("links") or []
        if not nid or nid in _used_nasa or not links:
            continue
        href = links[0].get("href", "")
        if not href:
            continue
        for variant in ("~large.jpg", "~medium.jpg", "~small.jpg"):
            url = re.sub(r"~(thumb|small|medium|large)\.jpg$", variant, href)
            try:
                img_r = requests.get(url, headers={"User-Agent": "cosmic-bites-bot"}, timeout=30)
                if img_r.ok and len(img_r.content) > 25_000:
                    dest.write_bytes(img_r.content)
                    _used_nasa.add(nid)
                    return True
            except Exception:
                continue
    return False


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
                f"fontcolor={ACCENT_GOLD}:shadowx=2:shadowy=2:shadowcolor=black@0.8:"
        f"x=(w-text_w)/2:y={card_y + 24}:{en}"
    )

    for idx, line in enumerate(lines):
        f = WORK / f"hook_line_{idx}.txt"
        f.write_text(line, encoding="utf-8")
        ly = card_y + card_pad_top + idx * line_h
        parts.append(
            f"drawtext=fontfile={FONT}:textfile={f}:expansion=none:fontsize=52:"
            f"fontcolor=white:borderw=4:bordercolor=black:shadowx=3:shadowy=3:"
            f"shadowcolor=black@0.85:x=(w-text_w)/2:y={ly}:{en}"
        )
    return ",".join(parts)


def _chunk_color(chunk: str, hook_words: set) -> str:
    """Gold for numbers, electric cyan for key topic/impact words, crisp white otherwise."""
    if any(ch.isdigit() for ch in chunk):
        return ACCENT_GOLD
    tokens = [re.sub(r"[^A-Z0-9]", "", w) for w in chunk.split()]
    if any(tok and (tok in IMPACT_WORDS or tok in hook_words) for tok in tokens):
        return ACCENT_CYAN
    return "white"


def caption_filters(i: int, text: str, length: float, hook: str = "", min_start: float = 0.0) -> str:
    """Sleek minimalist captions: 2-4 words at a time in the clean lower third with soft shadow.
    Numbers glow solar gold, key topic/impact words glow electric cyan."""
    words = text.upper().split() if not MINIMAL_STYLE else text.split()
    chunks, cur = [], []
    max_words = 3 if not MINIMAL_STYLE else 4
    max_chars = 15 if not MINIMAL_STYLE else 24
    for w in words:
        if cur and (len(cur) >= max_words or len(" ".join(cur + [w])) > max_chars):
            chunks.append(" ".join(cur))
            cur = []
        cur.append(w)
    if cur:
        chunks.append(" ".join(cur))

    hook_words = {re.sub(r"[^A-Z0-9]", "", w) for w in hook.upper().split() if len(w) >= 4}
    speech = max(length - 0.14, 0.4)
    total = sum(len(c) for c in chunks) or 1
    t, parts = 0.0, []
    for k, chunk in enumerate(chunks):
        dur = speech * len(chunk) / total
        end = length if k == len(chunks) - 1 else t + dur
        vis_start = max(t, min_start)
        t += dur
        if end <= vis_start + 0.05:
            continue
        f = WORK / f"cap{i}_{k}.txt"
        f.write_text(chunk, encoding="utf-8")
        color = _chunk_color(chunk.upper(), hook_words)
        if MINIMAL_STYLE:
            parts.append(
                f"drawtext=fontfile={FONT}:textfile={f}:expansion=none:fontsize=42:"
                f"fontcolor={color}:shadowx=2:shadowy=3:shadowcolor=black@0.88:"
                f"x=(w-text_w)/2:y=h*0.76:"
                f"enable='between(t,{vis_start:.2f},{end:.2f})'"
            )
        else:
            parts.append(
                f"drawtext=fontfile={FONT}:textfile={f}:expansion=none:fontsize={VIDEO_W // 12}:"
                f"fontcolor={color}:borderw=5:bordercolor=black:shadowx=3:shadowy=3:"
                f"shadowcolor=black@0.8:box=1:boxcolor={CARD_NAVY}@0.48:boxborderw=10:"
                f"x=(w-text_w)/2:y=h*0.60:"
                f"enable='between(t,{vis_start:.2f},{end:.2f})'"
            )
    return ",".join(parts)


def _motion_params(i: int):
    """Alternate 4 camera drift styles so every scene feels dynamic."""
    moves = [
        (0.20, 0.80, 0.35, 0.55),  # left -> right + subtle down
        (0.80, 0.20, 0.60, 0.35),  # right -> left + subtle up
        (0.50, 0.50, 0.15, 0.85),  # vertical tilt down
        (0.75, 0.25, 0.20, 0.75),  # diagonal glide
    ]
    return moves[i % len(moves)]


def render_scene(i: int, total_scenes: int, scene: dict, cast: dict,
                 hook: str, label: str, lang: str = "en") -> Path:
    audio, img, clip, out = WORK / f"a{i}.mp3", WORK / f"i{i}.jpg", WORK / f"c{i}.mp4", WORK / f"s{i}.mp4"

    speaker = scene.get("speaker", "narrator")
    spoken = (scene.get("tts_text") or scene["text"]).strip()
    tts_lang = "hi" if lang == "mix" else "en"
    make_voice(spoken, audio, speaker, cast.get(speaker), lang=tts_lang)
    length = max(duration(audio) + 0.12, 0.5)

    queries = [
        scene["visual"],
        scene.get("visual_alt") or scene["visual"].split()[-1],
        scene["visual"].split()[-1],
        "james webb nebula",
        "deep space galaxy",
    ]
    use_img = USE_NASA_VISUALS and any(get_nasa_image(q, img) for q in queries)
    if not use_img:
        if not os.environ.get("PIXABAY_API_KEY") or not any(get_clip(q, clip, length) for q in queries):
            raise RuntimeError(f"No NASA image or Pixabay footage found for scene {i}")

    mark = WORK / "mark.txt"
    mark.write_text(CHANNEL, encoding="utf-8")

    overlays = []
    if i == 0:
        overlays.append(hook_card_filters(hook, label, length))
        caps = caption_filters(i, scene["text"], length, hook=hook, min_start=min(HOOK_CARD_SECS, length))
    else:
        caps = caption_filters(i, scene["text"], length, hook=hook, min_start=0.0)
    if caps:
        overlays.append(caps)

    if MINIMAL_STYLE:
        chrome = (
            f"drawtext=fontfile={FONT}:textfile={mark}:expansion=none:fontsize=18:"
            "fontcolor=white@0.55:shadowx=1:shadowy=1:shadowcolor=black@0.7:"
            "x=(w-text_w)/2:y=56"
        )
    else:
        track_x = 90
        track_w = VIDEO_W - track_x * 2
        fill_w = max(int(track_w * (i + 1) / max(total_scenes, 1)), 18)
        chrome = (
            f"drawtext=fontfile={FONT}:textfile={mark}:expansion=none:fontsize=22:"
            f"fontcolor=white@0.85:box=1:boxcolor={CARD_NAVY}@0.50:boxborderw=8:"
            "x=(w-text_w)/2:y=86,"
            f"drawbox=x={track_x}:y=128:w={track_w}:h=4:color=white@0.20:t=fill,"
            f"drawbox=x={track_x}:y=128:w={fill_w}:h=4:color={ACCENT_CYAN}@0.95:t=fill"
        )

    frames = max(int(length * 30), 15)
    if use_img:
        # Smooth alternating Ken Burns push-in / pull-out on high-res NASA imagery
        z_expr = "min(zoom+0.0009,1.16)" if i % 2 == 0 else "if(eq(on,1),1.16,max(zoom-0.0009,1.0))"
        vf = (
            f"scale=w={int(VIDEO_W * 1.3)}:h={int(VIDEO_H * 1.3)}:force_original_aspect_ratio=increase:flags=lanczos,"
            f"crop={int(VIDEO_W * 1.3)}:{int(VIDEO_H * 1.3)},"
            f"zoompan=z='{z_expr}':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':d={frames}:s={VIDEO_W}x{VIDEO_H}:fps=30,"
            "eq=contrast=1.16:saturation=1.14:gamma=0.96,"
            "unsharp=5:5:0.75:5:5:0.0,"
            "vignette=angle=PI/3.5,setsar=1,"
            f"{chrome}"
        )
        if overlays:
            vf += "," + ",".join(overlays)
        subprocess.run(
            ["ffmpeg", "-y", "-loglevel", "error", "-i", str(img), "-i", str(audio),
             "-t", f"{length:.2f}", "-vf", vf, "-af", "apad", "-map", "0:v", "-map", "1:a",
             "-r", "30", "-c:v", "libx264", "-preset", "fast", "-crf", "17",
             "-pix_fmt", "yuv420p", "-c:a", "aac", "-ar", "44100", "-ac", "2", str(out)],
            check=True,
        )
    else:
        start = random.uniform(0, max(0.0, duration(clip) - length))
        ax, bx, ay, by = _motion_params(i)
        scale_w = int(VIDEO_W * 1.20)
        scale_h = int(VIDEO_H * 1.20)
        vf = (
            f"scale=w={scale_w}:h={scale_h}:force_original_aspect_ratio=increase:flags=lanczos,"
            f"crop={VIDEO_W}:{VIDEO_H}:"
            f"x='(iw-ow)*({ax}+({bx}-{ax})*min(t/{length:.2f},1))':"
            f"y='(ih-oh)*({ay}+({by}-{ay})*min(t/{length:.2f},1))',"
            "eq=contrast=1.18:saturation=1.18:gamma=0.96:brightness=-0.02,"
            "unsharp=5:5:0.85:5:5:0.0,"
            "colorbalance=rs=-0.02:gs=0.00:bs=0.06:rh=0.02:bh=-0.02,"
            "vignette=angle=PI/3.6,setsar=1,fps=30,"
            f"{chrome}"
        )
        if overlays:
            vf += "," + ",".join(overlays)
        subprocess.run(
            ["ffmpeg", "-y", "-loglevel", "error", "-stream_loop", "-1", "-ss", f"{start:.2f}",
             "-i", str(clip), "-i", str(audio), "-t", f"{length:.2f}", "-vf", vf,
             "-af", "apad", "-map", "0:v", "-map", "1:a", "-r", "30", "-c:v", "libx264",
             "-preset", "fast", "-crf", "17", "-pix_fmt", "yuv420p",
             "-c:a", "aac", "-ar", "44100", "-ac", "2", str(out)],
            check=True,
        )
    return out


def concat(parts: list) -> Path:
    lst = WORK / "list.txt"
    lst.write_text("".join(f"file '{p.name}'\n" for p in parts))
    final = WORK / "final.mp4"
    subprocess.run(
        ["ffmpeg", "-y", "-loglevel", "error", "-f", "concat", "-safe", "0",
         "-i", str(lst), "-c", "copy", str(final)],
        check=True,
    )
    return final


# Warm, wondrous cosmic ambient pad (A-minor/add9 chord) + subtle opening pulse
# Replaces the old dark horror drone so factual space/Earth Reels feel cinematic and uplifting.
PAD = (
    "0.11*sin(2*PI*110*t)*(0.75+0.25*sin(2*PI*0.11*t))"
    "+0.08*sin(2*PI*164.81*t)*(0.7+0.3*sin(2*PI*0.08*t+0.8))"
    "+0.06*sin(2*PI*220*t)*(0.65+0.35*sin(2*PI*0.14*t+1.6))"
    "+0.04*sin(2*PI*246.94*t)*(0.5+0.5*sin(2*PI*0.06*t+2.4))"
    "+0.03*sin(2*PI*329.63*t)*(0.5+0.5*sin(2*PI*0.09*t+0.4))"
)
PULSE = "0.55*sin(2*PI*(55+110*exp(-4*t))*t)*exp(-3.2*t)"


def _atempo_chain(speed: float) -> str:
    """Build valid ffmpeg atempo filter chain for any speedup factor >= 1.0."""
    filters = []
    remaining = speed
    while remaining > 2.0:
        filters.append("atempo=2.0")
        remaining /= 2.0
    if abs(remaining - 1.0) > 0.005:
        filters.append(f"atempo={remaining:.4f}")
    return ",".join(filters)


def finish(src: Path, dst: Path) -> float:
    """Final pass: strict under-30s cap, voice polish, warm cosmic pad ducked under voice, 720p < 5 MB."""
    raw_dur = duration(src)
    speed = raw_dur / MAX_DURATION if raw_dur > MAX_DURATION else 1.0
    out_dur = raw_dur / speed
    if speed > 1.0:
        print(f"Trimming pace from {raw_dur:.2f}s -> {out_dur:.2f}s (speed {speed:.2f}x) to stay under 30s")

    tempo_prefix = f"{_atempo_chain(speed)}," if speed > 1.0 else ""
    pts_prefix = f"setpts=PTS/{speed:.4f}," if speed > 1.0 else ""

    audio_graph = (
        f"[0:a]{tempo_prefix}highpass=f=70,equalizer=f=150:t=q:w=1.2:g=2.0,"
        "equalizer=f=3400:t=q:w=1:g=2.0,"
        "acompressor=threshold=0.09:ratio=3:attack=5:release=140:makeup=2,"
        "asplit=2[vo][vsc];"
        f"[1:a]lowpass=f=720,aecho=0.8:0.82:360|680:0.28|0.18,volume=0.16,"
        f"afade=t=in:d=1.2,afade=t=out:st={max(out_dur - 1.8, 0):.2f}:d=1.8,"
        "aformat=channel_layouts=stereo[pad];"
        "[2:a]lowpass=f=280,volume=0.45,aformat=channel_layouts=stereo[pulse];"
        "[pad][vsc]sidechaincompress=threshold=0.03:ratio=8:attack=15:release=400[duck];"
        "[vo]aformat=channel_layouts=stereo[vos];"
        "[vos][duck][pulse]amix=inputs=3:duration=first:normalize=0,"
        "loudnorm=I=-14:TP=-1.5:LRA=9[aout];"
        f"[0:v]{pts_prefix}fps=30,format=yuv420p[vout]"
    )
    total_kbps = int(MAX_BYTES * 8 / out_dur / 1000)
    for share in (1.0, 0.85, 0.7, 0.55):
        vk = max(int(total_kbps * share) - 80, 150)
        subprocess.run(
            ["ffmpeg", "-y", "-loglevel", "error", "-i", str(src),
             "-f", "lavfi", "-i", f"aevalsrc={PAD}:s=44100:d={out_dur:.2f}",
             "-f", "lavfi", "-i", f"aevalsrc={PULSE}:s=44100:d=1.4",
             "-filter_complex", audio_graph, "-map", "[vout]", "-map", "[aout]",
             "-c:v", "libx264", "-preset", "slow", "-b:v", f"{vk}k", "-g", "60", "-bf", "2",
             "-fps_mode", "cfr",
             "-maxrate", f"{int(vk * 1.25)}k", "-bufsize", f"{vk * 2}k",
             "-pix_fmt", "yuv420p", "-profile:v", "high", "-r", "30",
             "-c:a", "aac", "-b:a", "80k", "-ar", "44100",
             "-movflags", "+faststart", "-use_editlist", "0", "-t", f"{out_dur:.2f}", str(dst)],
            check=True,
        )
        if dst.stat().st_size < MAX_BYTES:
            return out_dur
    return out_dur


def main() -> None:
    history = json.loads(HISTORY.read_text()) if HISTORY.exists() else []
    script_file = os.environ.get("SCRIPT_FILE", "").strip()
    if script_file:  # render a story you wrote yourself
        script = json.loads(Path(script_file).read_text(encoding="utf-8"))
        lang = script.get("lang", "en")
        script["hook"] = _clean_hook(script.get("hook", ""), script.get("title", ""))
        script["label"] = _clean_label(script.get("label", "SPACE RAAZ" if lang == "mix" else "SPACE FACT"))
        print("Using script file:", script_file)
    else:
        lang = pick_lang(history)
        script = generate_script(history, lang=lang)
    role = pick_voice_role(lang, history)
    if not SERIES_ON:  # mix male & female character voices naturally across scenes for engaging storytelling
        voice_roles = ["narrator", "female"] if role == "narrator" else ["female", "narrator"]
        for idx, s in enumerate(script["scenes"]):
            # Opening hook & closing payoff use lead voice; middle scenes alternate male/female naturally
            if idx == 0 or idx == len(script["scenes"]) - 1:
                s["speaker"] = voice_roles[0]
            else:
                s["speaker"] = voice_roles[idx % 2]
        print(f"Language mode: {lang} | Lead voice: {role} | Mixed male/female cast")
    print("Topic:", script["topic"])
    print("Hook:", script["hook"])

    cast = build_cast(script, history)
    print("Cast:", cast)
    scenes = script["scenes"]
    parts = [
        render_scene(i, len(scenes), s, cast, script["hook"], script["label"], lang=lang)
        for i, s in enumerate(scenes)
    ]
    final = concat(parts)

    out = Path("out")
    out.mkdir(exist_ok=True)
    final_dur = finish(final, out / "short.mp4")

    raw_title = _clean_title_text(script["title"])
    max_raw = 100 - len(" #Shorts")
    title = f"{raw_title[:max_raw].rstrip()} #Shorts"
    yt_hashtags = build_hashtags(script, lang=lang, final_tag="#Shorts")
    social_hashtags = build_hashtags(script, lang=lang, final_tag="#Reels")
    clean_desc = _clean_markdown(script.get("description", ""))
    question = _clean_markdown(script.get("question", ""))
    def _ending(ch_name: str) -> str:
        return (
            f"Roz 1 naya space aur Earth fact ke liye {ch_name} ko follow karein."
            if lang == "mix"
            else f"Follow {ch_name} for 1 mind-bending space & Earth fact daily."
        )

    yt_desc_lines = [clean_desc]
    if question:
        yt_desc_lines.append(question)
    yt_desc_lines.append(_ending(YT_CHANNEL_NAME))
    yt_desc_lines.append(" ".join(yt_hashtags))
    description_body = "\n\n".join(yt_desc_lines) + "\n"

    fb_desc_lines = [clean_desc]
    if question:
        fb_desc_lines.append(question)
    fb_desc_lines.append(_ending(FB_CHANNEL_NAME))
    fb_desc_lines.append(" ".join(social_hashtags))
    fb_description = "\n\n".join(fb_desc_lines) + "\n"

    ig_desc_lines = [clean_desc]
    if question:
        ig_desc_lines.append(question)
    ig_desc_lines.append(_ending(IG_CHANNEL_NAME))
    ig_desc_lines.append(" ".join(social_hashtags))
    ig_caption = f"{raw_title}\n\n" + "\n\n".join(ig_desc_lines) + "\n"

    raw_tags = [str(t).strip() for t in script.get("tags", []) if str(t).strip()]
    clean_tags = list(dict.fromkeys(raw_tags + [h.lstrip("#") for h in yt_hashtags]))[:15]

    (out / "title.txt").write_text(title, encoding="utf-8")
    (out / "description.txt").write_text(description_body, encoding="utf-8")
    (out / "ig_caption.txt").write_text(ig_caption, encoding="utf-8")
    (out / "fb_title.txt").write_text(raw_title, encoding="utf-8")
    (out / "fb_description.txt").write_text(fb_description, encoding="utf-8")
    (out / "meta.json").write_text(
        json.dumps(
            {
                "title": title,
                "raw_title": raw_title,
                "yt_title": title,
                "yt_description": description_body,
                "ig_caption": ig_caption,
                "fb_title": raw_title,
                "fb_description": fb_description,
                "yt_channel": YT_CHANNEL_NAME,
                "ig_channel": IG_CHANNEL_NAME,
                "fb_channel": FB_CHANNEL_NAME,
                "tags": clean_tags,
                "lang": lang,
                "contains_synthetic_media": True,
                "is_ai_generated": True,
            },
            indent=2,
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (out / "notes.txt").write_text(
        f"TITLE (copy this):\n{title}\n\n"
        f"DESCRIPTION (copy this):\n{description_body}",
        encoding="utf-8",
    )

    entry = {
        "topic": script["topic"],
        "title": raw_title,
        "hook": script["hook"],
        "lang": lang,
        "voice_role": role,
        "cast": cast,
    }
    if "episode" in script:
        entry["episode"] = script["episode"]
        entry["summary"] = script.get("summary", "")
    history.append(entry)
    HISTORY.write_text(json.dumps(history, indent=2), encoding="utf-8")
    print("Duration:", f"{final_dur:.2f}s")
    print("YouTube Hashtags:", " ".join(yt_hashtags))
    print("Social Hashtags:", " ".join(social_hashtags))
    print("Saved out/short.mp4")


if __name__ == "__main__":
    main()
