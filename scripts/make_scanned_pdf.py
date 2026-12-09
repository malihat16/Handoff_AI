"""Generate a scan-like, image-only invoice PDF (no text layer) to try OCR: python scripts/make_scanned_pdf.py"""
import random
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont

OUT = Path(__file__).resolve().parent.parent / "samples" / "pdf" / "palm_logistics_scanned.pdf"
FONTS = [
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
    "/Library/Fonts/Arial.ttf",
    "C:/Windows/Fonts/arial.ttf",
]
LINES = [
    "Palm Logistics FZCO",
    "TAX INVOICE",
    "",
    "Invoice No: PL-2026-0456",
    "Invoice Date: 2026-10-08",
    "Due Date: 2026-11-07",
    "Bill To: Northwind Retail",
    "",
    "Freight Dubai - Riyadh (8 pallets)      AED 2,400.00",
    "Customs handling                        AED 300.00",
    "",
    "Subtotal: AED 2,700.00",
    "VAT (5%): AED 135.00",
    "Total Amount Due: AED 2,835.00",
]


def font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    for path in FONTS:
        if Path(path).exists():
            return ImageFont.truetype(path, size)
    return ImageFont.load_default()


random.seed(7)
page = Image.new("L", (1240, 1754), 247)          # A4 at 150 dpi
draw = ImageDraw.Draw(page)
y = 150
for i, text in enumerate(LINES):
    draw.text((120, y), text, fill=25, font=font(40 if i == 0 else 30))
    y += 56
noise = Image.effect_noise(page.size, 14)
page = Image.blend(page, noise, 0.07).rotate(0.6, fillcolor=245, resample=Image.BICUBIC).filter(ImageFilter.GaussianBlur(0.7))
OUT.parent.mkdir(parents=True, exist_ok=True)
page.convert("RGB").save(OUT, "PDF", resolution=150)
print(f"wrote {OUT}")
