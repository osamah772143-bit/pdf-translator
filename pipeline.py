"""معالجة الملف: تقسيم الصفحات، OCR، ترجمة، إعادة رسم، دمج."""
import functools
import io
import os
import time

import arabic_reshaper
import easyocr
import fitz  # PyMuPDF
import numpy as np
from bidi.algorithm import get_display
from deep_translator import GoogleTranslator
from PIL import Image, ImageDraw, ImageFont

# الاسم: (رمز EasyOCR، رمز Google)
SOURCE_LANGS = {
    "الإنجليزية": ("en", "en"),
    "الفرنسية": ("fr", "fr"),
    "الألمانية": ("de", "de"),
    "الإسبانية": ("es", "es"),
    "التركية": ("tr", "tr"),
    "الروسية": ("ru", "ru"),
    "الصينية المبسطة": ("ch_sim", "zh-CN"),
    "اليابانية": ("ja", "ja"),
}
TARGET_LANGS = {
    "العربية": "ar", "الفارسية": "fa", "الأردية": "ur",
    "الإنجليزية": "en", "الفرنسية": "fr", "التركية": "tr",
}
RTL = {"ar", "fa", "ur"}
DPI = 220

FONTS = [
    os.environ.get("PDF_FONT", ""),
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "font.ttf"),
    "C:/Windows/Fonts/arial.ttf",
    "C:/Windows/Fonts/tahoma.ttf",
    "/System/Library/Fonts/Supplemental/Arial.ttf",
    "/usr/share/fonts/truetype/noto/NotoNaskhArabic-Regular.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
]


def find_font():
    for path in FONTS:
        if path and os.path.isfile(path):
            return path
    raise RuntimeError("لم أجد خطاً يدعم العربية. ضع ملف font.ttf بجانب البرنامج.")


def load_font(path, size):
    # BASIC يمنع Pillow من عكس النص مرة ثانية (عند توفر libraqm)
    return ImageFont.truetype(path, size, layout_engine=ImageFont.Layout.BASIC)


def shape(line, lang):
    if lang not in RTL:
        return line
    # إعادة التشكيل للعربية فقط حتى لا تتأثر حروف الفارسية/الأردية الخاصة سلباً
    return get_display(arabic_reshaper.reshape(line), base_dir="R")


def wrap(draw, text, font, width, lang):
    lines, current = [], ""
    for word in text.split():
        trial = f"{current} {word}".strip()
        if current and draw.textlength(shape(trial, lang), font=font) > width:
            lines.append(current)
            current = word
        else:
            current = trial
    return lines + [current] if current else lines


def draw_block(draw, rect, text, color, font_path, lang):
    """يختار أكبر حجم خط يجعل النص يتسع داخل المربع."""
    x0, y0, x1, y1 = rect
    w, h = x1 - x0, y1 - y0
    for size in range(min(int(h), 72), 7, -1):
        font = load_font(font_path, size)
        lines = wrap(draw, text, font, w, lang)
        step = int(size * 1.3)
        widest = max(draw.textlength(shape(l, lang), font=font) for l in lines)
        if step * len(lines) <= h and widest <= w:
            break
    y = y0 + max(0, (h - step * len(lines)) / 2)
    for line in lines:
        visual = shape(line, lang)
        length = draw.textlength(visual, font=font)
        x = x1 - length if lang in RTL else x0
        draw.text((x, y), visual, font=font, fill=color)
        y += step


def background_color(pixels, rect):
    """وسيط ألوان حافة المربع = لون الخلفية تقريباً."""
    x0, y0, x1, y1 = rect
    area = pixels[y0:y1, x0:x1]
    edge = np.concatenate([area[0], area[-1], area[:, 0], area[:, -1]])
    return tuple(int(c) for c in np.median(edge, axis=0))


def translate(translator, text):
    for attempt in range(3):
        try:
            # حد Google المجاني 5000 حرف لكل طلب
            result = translator.translate(text[:4900])
            if result:
                return result
        except Exception:
            time.sleep(1.5 * (attempt + 1))
    return None


@functools.lru_cache(maxsize=1)  # نموذج واحد في الذاكرة
def get_reader(code):
    return easyocr.Reader([code] if code == "en" else [code, "en"], gpu=False)


def process_image(path, reader, translator, font_path, target):
    """يترجم صورة صفحة واحدة في مكانها، ويعيد (عدد الكتل، عدد الإخفاقات)."""
    image = Image.open(path).convert("RGB")
    pixels = np.array(image)
    blocks = reader.readtext(pixels, paragraph=True)

    jobs, failed = [], 0
    for box, text in blocks:
        xs, ys = [p[0] for p in box], [p[1] for p in box]
        rect = (max(0, int(min(xs)) - 2), max(0, int(min(ys)) - 2),
                min(image.width, int(max(xs)) + 2), min(image.height, int(max(ys)) + 2))
        if rect[2] <= rect[0] or rect[3] <= rect[1] or not any(c.isalpha() for c in text):
            continue  # الأرقام والرموز تبقى كما هي
        result = translate(translator, text)
        if result is None:
            failed += 1  # نُبقي النص الأصلي بدل مسحه
            continue
        jobs.append((rect, result, background_color(pixels, rect)))

    draw = ImageDraw.Draw(image)
    for rect, _, bg in jobs:
        draw.rectangle(rect, fill=bg)
    for rect, text, bg in jobs:
        dark = 0.299 * bg[0] + 0.587 * bg[1] + 0.114 * bg[2] < 128
        draw_block(draw, rect, text, "white" if dark else "black", font_path, target)
    image.save(path)
    return len(jobs) + failed, failed


def run(pdf_path, workdir, source_name, target_name, report):
    """report(نسبة من 0 إلى 1، رسالة). يعيد (مسار الناتج، تحذيرات)."""
    ocr_code, src = SOURCE_LANGS[source_name]
    target = TARGET_LANGS[target_name]
    font_path = find_font()

    report(0, "جاري تقسيم الصفحات...")
    pages = []  # (مسار الصورة، العرض، الارتفاع) بالترتيب
    with fitz.open(pdf_path) as doc:
        if doc.needs_pass:
            raise RuntimeError("الملف محمي بكلمة مرور.")
        total = doc.page_count
        for i, page in enumerate(doc):
            path = os.path.join(workdir, f"page_{i + 1:05d}.png")
            page.get_pixmap(dpi=DPI, alpha=False).save(path)
            pages.append((path, page.rect.width, page.rect.height))
            report(0.1 * (i + 1) / total, f"جاري تقسيم الصفحات... {i + 1}/{total}")

    report(0.1, "جاري تحميل نموذج OCR (قد يستغرق دقائق في أول مرة)...")
    reader = get_reader(ocr_code)
    translator = GoogleTranslator(source=src, target=target)

    found = failed = 0
    for i, (path, _, _) in enumerate(pages):
        report(0.1 + 0.8 * i / total, f"جاري ترجمة الصفحة {i + 1} من {total}...")
        count, errors = process_image(path, reader, translator, font_path, target)
        found += count
        failed += errors

    if found == 0:
        raise RuntimeError("لم يُعثر على أي نص. تحقق من لغة المصدر وجودة المسح.")
    if failed == found:
        raise RuntimeError("فشلت الترجمة بالكامل. تحقق من اتصال الإنترنت.")

    report(0.9, "جاري دمج الملف...")
    output = os.path.join(workdir, "translated.pdf")
    with fitz.open() as result:
        for path, width, height in pages:
            buffer = io.BytesIO()
            with Image.open(path) as image:
                image.save(buffer, "JPEG", quality=88)
            page = result.new_page(width=width, height=height)
            page.insert_image(page.rect, stream=buffer.getvalue())
        result.save(output, garbage=3, deflate=True)

    warning = f"تعذرت ترجمة {failed} من {found} كتلة نصية وبقيت بلغتها الأصلية." if failed else ""
    report(1, "اكتملت الترجمة.")
    return output, warning
