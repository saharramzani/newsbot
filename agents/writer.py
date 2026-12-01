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
    tone = (f"\n## لحن این رسانه (مهم‌تر از لحن نمونه)\nنریشن و هوک را با این لحن بنویس و narration_tone را هم همین بگذار: "
            f"{t}\n") if t else ""
    system = brand.text("writer_style") + tone + (OUTPUT_SPEC + MULTI_SOURCE).replace("{hashtag}", brand.hashtag).replace("{outlet}", brand.name)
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

DIACRITIZE = """تو ویراستار متن گوینده (برای موتور تبدیل متن به گفتار) هستی. متن نریشن فارسی را بگیر و فقط روی کلمه‌هایی اعراب
(زیر، زبر، پیش، تشدید، سکون) بگذار که ممکن است اشتباه خوانده شوند: کلمه‌های دوخوانشی (مثل کُرد/کَرد، مُلک/مِلک)، نام‌های خاص
و خارجی، کلمه‌های عربی و کم‌کاربرد، و جایی که کسره‌ی اضافه برای درست خواندن لازم است. کلمه‌های ساده و رایج را بدون اعراب
بگذار. هیچ کلمه، حرف، فاصله یا علامتی را اضافه، حذف یا جابه‌جا نکن؛ فقط اعراب اضافه کن.
خروجی فقط خود متن اعراب‌گذاری‌شده باشد، بدون هیچ توضیحی."""


def strip_harakat(text: str) -> str:
    return HARAKAT.sub("", text)


def _same(a: str, b: str) -> bool:
    return " ".join(strip_harakat(a).split()) == " ".join(strip_harakat(b).split())


async def diacritize(narration: str) -> str:
    """The narration with diacritics on words a voice could misread. Returns the narration unchanged if the AI
    changed anything but diacritics (the subtitles use the plain text, and both must have the same words)."""
    if not narration.strip():
        return narration
    try:
        text, _ = await asyncio.to_thread(llm.generate, DIACRITIZE, narration, False, 3000)
    except Exception:
        return narration
    text = text.strip().strip("`").strip()
    return text if text and _same(text, narration) else narration
