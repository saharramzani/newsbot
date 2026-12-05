"""Writer: turns one approved news item into a full media package (cover options, angle, narration, caption, web text)."""
import asyncio
import json
import re
from pathlib import Path

import brands
from services import llm
from services.sources_fa import source_fa


OUTPUT_SPEC = """
خروجی: فقط یک آبجکت JSON (بدون ```) با این کلیدها:
- cover_options: لیست دقیقاً ۳ گزینه‌ی تیتر کاور؛ هر گزینه {"title": "تیتر کامل", "lines": ["خط۱", "خط۲", "خط۳"]}
  (lines همان تیتر است که برای چاپ روی کاور به ۲ یا ۳ خط کوتاه شکسته شده؛ هر خط ۱ تا ۳ کلمه؛ خط آخر ضربه‌ی اصلی.
  در lines، یک یا دو کلمه‌ی کلیدی کل تیتر (نام کشور، شخص، عدد یا کلمه‌ی ضربه) را بین دو ستاره بگذار تا با رنگ دیگر
  برجسته شود، مثل: "ضربه به *ایران* در ۲۰۲۷". در title ستاره نگذار.)
- topic: موضوع
- references: منبع و رفرنس
- angle: زاویه دید رسانه‌ای
- hook: قلاب جذابیت
- narration_tone: لحن نریشن (چند صفت)
- narration: متن نریتور
- caption: کپشن کامل اینستاگرام (بدون هشتگ و بدون خط «منبع:»)
- hashtags: لیست هشتگ‌ها (اولی {hashtag})
- flags: لیست جمله‌های تفسیری یا تأییدنشده که کاربر باید بررسی کند
- web_article: متن خبر برای سایت {outlet}، به سبک «هرم وارونه»:
  {"rootitr": "روتیتر کوتاه (زمینه یا گوینده)", "title": "تیتر خبری دقیق، حداکثر ۱۲ کلمه",
   "lead": "لید: ۱ یا ۲ جمله که مهم‌ترین واقعیت‌ها را می‌گوید (چه کسی، چه گفت/کرد، کجا، کی، چرا)",
   "body": ["پاراگراف‌ها به ترتیب اهمیتِ نزولی: اول جزئیات و نقل‌قول‌های اصلی، بعد واکنش‌ها و جزئیات تکمیلی، آخر زمینه و پیشینه"],
   "tags": ["۵ تا ۸ کلیدواژه برای سایت"]}
  قواعد متن سایت: فارسی رسمی و نوشتاری خبری (نه محاوره‌ای، نه شعاری)، بی‌طرف و دقیق؛ روتیتر هرگز «اختصاصی» یا «گزارش {outlet}» نباشد (خبر از منبع دیگری است)؛ هیچ تحلیل، پیش‌بینی، جمع‌بندی یا «تحلیلگران معتقدند» از خودت ننویس (فقط اگر عیناً در خبر ورودی آمده)؛ نام منبع فقط همان منبع خبر ورودی و کسانی که در خبر نقل شده‌اند؛ جمله‌ی اول لید با «به گزارش {outlet} به نقل از [منبع خبر]،» شروع شود؛ ۱۵۰ تا ۳۰۰ کلمه در ۳ تا ۵ پاراگراف، ولی اگر خبر ورودی کوتاه است متن هم کوتاه‌تر (برای طولانی کردن چیزی اضافه نکن)؛ بدون ایموجی و هشتگ؛ فقط واقعیت‌های «خبر ورودی»، نقل‌قول‌ها عیناً و با نام گوینده؛ ادعاها با «مدعی شد/اعلام کرد» نسبت داده شوند.
"""


MULTI_SOURCE = """
اگر «خبر ورودی» فیلد sources دارد، یعنی چند رسانه همین خبر را منتشر کرده‌اند و به ترتیب زمان انتشار مرتب شده‌اند (اولی، اول منتشر کرده). از متن همه‌ی آن‌ها استفاده کن و هر جا منبع را می‌آوری (references، لید و متن سایت، کپشن) آن‌ها را به همان ترتیب بیاور؛ لید سایت: «به گزارش {outlet} به نقل از [منبع اول]، …» و منابع بعدی در متن («… [منبع دوم] نیز گزارش داد …»).
"""


def _persian_sources(news: dict) -> dict:
    """Outlet names as readers know them (گاردین, not «The Guardian (Middle East)»), for references and the lead."""
    news = dict(news)
    news["source"] = source_fa(news)
    if isinstance(news.get("sources"), list):
        news["sources"] = [dict(x, source=source_fa(x)) for x in news["sources"]]
    return news


async def write_package(news: dict, feedback: str | None = None, previous: dict | None = None, brand=None) -> dict:
    brand = brands.get(getattr(brand, "key", brand))
    t = brands.tone(brand)
    tone = (f"\n## لحن این رسانه (مهم‌تر از لحن نمونه؛ ساختار و هیجانِ «سبک محتوا» سر جایش می‌ماند)\n"
            f"نریشن و هوک را با این لحن بنویس و narration_tone را هم همین بگذار: "
            f"{t}\n") if t else ""
    content = "\n".join(l for l in brand.text("content_style").splitlines() if not l.startswith("# "))
    system = brand.text("writer_style") + "\n" + content + tone + (OUTPUT_SPEC + MULTI_SOURCE).replace("{hashtag}", brand.hashtag).replace("{outlet}", brand.name)
    news = _persian_sources(news)
    note = news.pop("user_note", "")
    user = "خبر ورودی:\n" + json.dumps(news, ensure_ascii=False, indent=2)
    if note:  # what the user wrote next to their link: extra facts from them, or how they want it written
        user += f"\n\nتوضیح کاربر کنار این خبر (اگر دستور است اجرا کن؛ اگر اطلاعات است، جزو خبر ورودی است):\n{note}"
    if previous and feedback:
        user += "\n\nنسخه‌ی قبلی:\n" + json.dumps(previous, ensure_ascii=False)
        user += f"\n\nبازخورد کاربر (اعمال کن):\n{feedback}"
    text, _ = await asyncio.to_thread(llm.generate, system, user, False, 7000)
    m = re.search(r"\{.*\}", text, re.S)
    if not m:
        raise ValueError("Writer returned no JSON:\n" + text[:500])
    return json.loads(m.group(0))


# ---------- diacritics for the voice ----------
HARAKAT = re.compile("[\u064B-\u0652\u0670\u0654\u0655]")

DIACRITIZE = """تو ویراستار متن گوینده برای موتور تبدیل متن به گفتار (ElevenLabs) هستی. این موتور فارسی را بدون اعراب زیاد
اشتباه می‌خواند، پس متن نریشن را «کامل و سخاوتمندانه» اعراب‌گذاری کن تا درست خوانده شود:
- کسره‌ی اضافه را همیشه بگذار (روی حرف آخر کلمه‌ی اول ترکیب): قیمتِ نفت، بازارِ مسکن، رئیس‌جمهورِ آمریکا، وزیرِ خارجه.
- هر کلمه‌ای که بیش از یک خوانش دارد: کُرد/کَرد، مُلک/مِلک، سَر/سِر، کِشتی/کُشتی، شِکر/شُکر، حَمل/حُمل، بِرد/بُرد.
- نام‌های خاص ایرانی و خارجی، اسم کشورها و شهرها و شرکت‌ها: تِرامپ، نِتانیاهو، عِراقچی، اوپِک، هُرمُز.
- کلمه‌های عربی‌تبار، کم‌کاربرد یا تخصصی، و هر جا تشدید هست: مُذاکِره، تَحریم، مُتَحِدان، اِقتِصاد، تَوَرُّم، نَقدینگی.
- فعل‌ها و کلمه‌هایی که خوانششان به حرکت وابسته است: بِکُشَد، می‌گُذارَد، گُفت، شُد.
- عددها و کلمه‌های خیلی ساده (و، در، به، از، این، که، با، را) را دست نزن.
به‌طور معمول دست‌کم یک‌سوم تا نیمی از کلمه‌ها باید دست‌کم یک حرکت بگیرند؛ در شک، اعراب بگذار.
قانون سخت: هیچ کلمه، حرف، فاصله، نیم‌فاصله یا علامتی را اضافه، حذف، عوض یا جابه‌جا نکن؛ فقط حرکت‌ها
(َ ِ ُ ّ ْ ً) را اضافه کن.

نمونه:
ورودی: ترامپ گفت تحریم‌های نفتی ایران ادامه دارد و قیمت نفت بالا رفت!
خروجی: تِرامپ گُفت تَحریم‌هایِ نَفتیِ ایران اِدامه دارَد و قیمَتِ نَفت بالا رَفت!

خروجی فقط خود متن اعراب‌گذاری‌شده باشد، بدون هیچ توضیحی."""


def strip_harakat(text: str) -> str:
    return HARAKAT.sub("", text)


def _same(a: str, b: str) -> bool:
    return " ".join(strip_harakat(a).split()) == " ".join(strip_harakat(b).split())


def merge_harakat(plain: str, marked: str) -> str:
    """The plain text with the diacritics of `marked`, word by word: a word the AI changed (a letter, a half-space)
    stays plain, the others keep their diacritics. The words (and so the subtitles) never change."""
    p_words, m_words = plain.split(" "), marked.split(" ")
    if len(p_words) != len(m_words):  # the AI moved spaces around: compare whole lines instead
        p_words, m_words = plain.split(), marked.split()
        if len(p_words) != len(m_words):
            return plain if not _same(marked, plain) else marked
        return " ".join(m if strip_harakat(m) == strip_harakat(w) else w for w, m in zip(p_words, m_words))
    return " ".join(m if strip_harakat(m) == strip_harakat(w) else w for w, m in zip(p_words, m_words))


async def diacritize(narration: str) -> str:
    """The narration with diacritics where a voice could misread it (generously: ezafe, names, ambiguous words).
    Only diacritics are taken from the AI; the words stay exactly the same (the subtitles use the plain text)."""
    if not narration.strip():
        return narration
    try:
        text, _ = await asyncio.to_thread(llm.generate, DIACRITIZE, narration, False, 3000)
    except Exception:
        return narration
    text = text.strip().strip("`").strip()
    return apply_pronunciations(merge_harakat(narration, text) if text else narration)


# ---------- the user's own diacritics for a word, remembered for every outlet ----------
PRON_FILE = Path(__file__).resolve().parent.parent / "pronunciations.json"  # not in git
WORD = re.compile(r"[\w\u064B-\u0652\u0670\u0654\u0655\u200c]+")


def pronunciations() -> dict[str, str]:
    try:
        return json.loads(PRON_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def save_pronunciations(forms: list[str]) -> list[str]:
    """Remember words written with diacritics (e.g. «کُرد»); returns the ones saved."""
    data = pronunciations()
    saved = []
    for f in forms:
        base = strip_harakat(f)
        if base and base != f:
            data[base] = f
            saved.append(f)
    tmp = PRON_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(PRON_FILE)
    return saved


def apply_pronunciations(text: str, forms: dict[str, str] | None = None) -> str:
    """Every word whose plain form has a remembered pronunciation gets it (also before a half-space suffix:
    «کُرد» -> «کُردها»). Only diacritics change."""
    forms = pronunciations() if forms is None else forms
    if not forms:
        return text

    def fix(m):
        tok = m.group(0)
        plain = strip_harakat(tok)
        for base, form in forms.items():
            if plain == base:
                return form
            if plain.startswith(base + "\u200c"):
                rest = strip_harakat(tok)[len(base):]
                return form + rest
        return tok
    return WORD.sub(fix, text)
