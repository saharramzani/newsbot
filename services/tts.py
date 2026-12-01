"""ElevenLabs text-to-speech. (Whisper cannot synthesize speech; it is used in stt.py.)"""
import hashlib
import shutil
import time
from pathlib import Path

import httpx

import config

CACHE_DIR = config.WORK_DIR / "tts_cache"


def clean_for_tts(text: str) -> str:
    # '/' is only a pause marker for the human reader; turn it into a short pause.
    return text.replace("/", "...").strip()


FALLBACK_STATUSES = {"quota_exceeded", "invalid_api_key", "detected_unusual_activity", "missing_permissions"}


class ElevenLabsError(RuntimeError):
    def __init__(self, msg, status=""):
        super().__init__(msg)
        self.status = status


def synthesize(text: str, out_path: Path) -> Path:
    return synthesize_with_info(text, out_path)[0]


def synthesize_with_info(text: str, out_path: Path, engine: str | None = None,
                         voice_id: str | None = None, voice: dict | None = None) -> tuple[Path, str]:
    """ElevenLabs first; if its credits run out (or the key stops working) and a fallback is configured, use the
    free Microsoft Edge voice. Returns (path, engine) with engine 'elevenlabs' or 'edge'.

    engine='edge' (a free preview) or TTS_ENGINE=edge in .env skips ElevenLabs entirely: no credits are used.
    """
    voice = voice or {}
    edge_voice, edge_rate = voice.get("edge_voice") or config.EDGE_VOICE, voice.get("edge_rate") or config.EDGE_RATE
    if (engine or config.TTS_ENGINE) == "edge":
        return _edge(text, out_path, edge_voice, edge_rate), "edge"
    try:
        return _elevenlabs(text, out_path, voice_id or config.ELEVENLABS_VOICE_ID, voice.get("elevenlabs")), "elevenlabs"
    except ElevenLabsError as e:
        missing_key = not (config.ELEVENLABS_API_KEY and (voice_id or config.ELEVENLABS_VOICE_ID))
        if config.FALLBACK_TTS != "edge" or not (missing_key or e.status in FALLBACK_STATUSES):
            raise
        return _edge(text, out_path, edge_voice, edge_rate), "edge"


def voices() -> list[dict]:
    """The voices of the ElevenLabs account (own, cloned and saved library voices), with their free preview."""
    import httpx
    r = httpx.get("https://api.elevenlabs.io/v1/voices", headers={"xi-api-key": config.ELEVENLABS_API_KEY},
                  timeout=30)
    if r.status_code != 200:
        try:
            detail = r.json().get("detail") or {}
        except ValueError:
            detail = {}
        status = detail.get("status", "") if isinstance(detail, dict) else ""
        msg = detail.get("message", "") if isinstance(detail, dict) else str(detail)
        if status == "missing_permissions" or "permission" in msg.lower():
            hint = ("کلید API اجازه‌ی خواندن فهرست صداها را ندارد. در سایت ElevenLabs: Developers ← API Keys ← "
                    "کلید فعلی را ویرایش کنید و دسترسی Voices را روی Read (یا Access) بگذارید. یا شناسه‌ی صدا را "
                    "دستی وارد کنید.")
        elif r.status_code == 401:
            hint = "کلید ELEVENLABS_API_KEY روی سرور پذیرفته نشد (اشتباه، حذف‌شده یا محدود)."
        else:
            hint = "ElevenLabs جواب نداد."
        raise RuntimeError(f"{hint}\n({r.status_code} {status} {msg})".strip())
    out = []
    for v in r.json().get("voices", []):
        labels = v.get("labels") or {}
        info = " · ".join(x for x in (labels.get("gender"), labels.get("accent"), labels.get("age")) if x)
        out.append({"id": v["voice_id"], "name": v.get("name", "?"), "info": info,
                    "preview": v.get("preview_url") or "", "category": v.get("category", "")})
    return out


def _edge(text: str, out_path: Path, voice: str | None = None, rate: str | None = None) -> Path:
    voice, rate = voice or config.EDGE_VOICE, rate or config.EDGE_RATE
    import asyncio

    import edge_tts
    key = hashlib.sha1(f"edge|{voice}|{rate}|{text}".encode()).hexdigest()
    cached = CACHE_DIR / f"{key}.mp3"
    if cached.exists() and cached.stat().st_size > 1000:
        shutil.copyfile(cached, out_path)
        return out_path
    last = None
    for attempt in range(3):
        try:
            asyncio.run(edge_tts.Communicate(clean_for_tts(text), voice, rate=rate)
                        .save(str(out_path)))
            break
        except Exception as e:
            last = e
            time.sleep(3 * (attempt + 1))
    else:
        raise RuntimeError(f"صدای رایگان مایکروسافت (Edge) هم ساخته نشد: {last}")
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(out_path, cached)
    return out_path


def _elevenlabs(text: str, out_path: Path, voice_id: str, settings: dict | None = None) -> Path:
    if not (config.ELEVENLABS_API_KEY and voice_id):
        raise ElevenLabsError("ELEVENLABS_API_KEY / ELEVENLABS_VOICE_ID not set", "invalid_api_key")
    # the same text with the same voice is never paid for twice (rebuilds, retries, a re-cut with another plan)
    key = hashlib.sha1(f"{voice_id}|{config.ELEVENLABS_MODEL}|{sorted((settings or {}).items())}|{text}".encode()).hexdigest()
    cached = CACHE_DIR / f"{key}.mp3"
    if cached.exists() and cached.stat().st_size > 1000:
        shutil.copyfile(cached, out_path)
        return out_path
    url = f"https://api.elevenlabs.io/v1/text-to-speech/{voice_id}"
    for attempt in range(4):  # network hiccups and ElevenLabs overloads are common; retry with back-off
        try:
            r = httpx.post(
                url,
                params={"output_format": "mp3_44100_128"},
                headers={"xi-api-key": config.ELEVENLABS_API_KEY},
                json={"text": clean_for_tts(text), "model_id": config.ELEVENLABS_MODEL,
                      **({"voice_settings": settings} if settings else {})},
                timeout=httpx.Timeout(180, connect=30),
            )
        except (httpx.TransportError, OSError):
            if attempt == 3:
                raise
            time.sleep(5 * (attempt + 1))
            continue
        if r.status_code in (400, 422) and settings:  # a setting this model does not accept: use the voice's defaults
            settings = None
            continue
        if r.status_code in (429, 500, 502, 503, 504) and attempt < 3:
            time.sleep(5 * (attempt + 1))
            continue
        break
    if r.status_code >= 400:
        raise ElevenLabsError(*_explain(r))
    out_path.write_bytes(r.content)
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(out_path, cached)
    for old in sorted(CACHE_DIR.glob("*.mp3"), key=lambda f: f.stat().st_mtime)[:-50]:  # keep the last 50
        old.unlink(missing_ok=True)
    return out_path


HINTS = {
    "quota_exceeded": "اعتبار (کاراکتر) حساب ElevenLabs تمام شده؛ پلن را شارژ/ارتقا دهید یا تا تمدید ماهانه صبر کنید.",
    "invalid_api_key": "کلید ELEVENLABS_API_KEY در فایل .env اشتباه است یا حذف شده؛ یک کلید جدید بسازید و جایگزین کنید.",
    "missing_permissions": "کلید ElevenLabs اجازه‌ی Text to Speech ندارد؛ در تنظیمات کلید، دسترسی Text to Speech را روشن کنید.",
    "detected_unusual_activity": "ElevenLabs حساب رایگان را به خاطر «فعالیت غیرعادی» (مثلاً VPN) محدود کرده؛ بدون VPN امتحان کنید یا پلن پولی بگیرید.",
    "voice_not_found": "صدای ELEVENLABS_VOICE_ID پیدا نشد؛ شناسه‌ی صدا در .env را چک کنید.",
}


def _explain(r) -> str:
    """ElevenLabs' own reason for an error, plus what to do about it."""
    try:
        detail = r.json().get("detail", {})
    except Exception:
        detail = {}
    if isinstance(detail, str):
        detail = {"message": detail}
    status, msg = detail.get("status", ""), detail.get("message", "") or r.text[:300]
    hint = HINTS.get(status, "")
    return (f"ElevenLabs خطای {r.status_code} داد ({status or 'بدون کد'}): {msg}" + (f"\n👉 {hint}" if hint else ""),
            status)
