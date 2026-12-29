"""Draws the slides with Pillow: photo, brand colours, text, logo. No AI and no database.

The AI never draws text or the logo. Code does, so spelling and branding are always right.
"""

import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont, ImageOps, ImageStat, features

SIZE = WIDTH, HEIGHT = 1080, 1350
MARGIN = 80
TEXT_WIDTH = WIDTH - 2 * MARGIN
FOOTER = HEIGHT - MARGIN - 20  # the middle of the dots and the contact label
LOGO_BOX = (260, 140)

FONTS = Path(__file__).parent / "fonts"
BOLD, REGULAR = "Poppins-Bold.ttf", "Poppins-Regular.ttf"

# For a business that hasn't chosen its colours
DEFAULT_COLOURS = {"primary": "#334155", "accent": "#38BDF8", "text": "#FFFFFF", "dark": "#0F172A"}
READABLE = 4.5  # WCAG's lowest contrast for normal text

# Characters the AI likes that the font lacks, and what looks the same
SAME_LOOK = str.maketrans({"\u2010": "-", "\u2011": "-", "\u00a0": " ", "\u202f": " ", "\u2009": " ", "\ufe0f": ""})

Rgb = tuple[int, int, int]


class SlideError(Exception):
    """The message is shown to the admin."""


@dataclass(frozen=True)
class Look:
    """What makes one business's slides its own."""

    name: str
    colours: dict[str, str] = field(default_factory=dict)
    logo: Image.Image | None = None
    contact: str = ""  # shown on the last slide


def rgb(colour: str) -> Rgb:
    return tuple(int(colour[i : i + 2], 16) for i in (1, 3, 5))


def contrast(one: Rgb, two: Rgb) -> float:
    """How easy one colour is to read on the other: 1 is impossible, 21 is black on white."""

    def light(colour: Rgb) -> float:
        parts = [c / 255 for c in colour]
        red, green, blue = [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in parts]
        return 0.2126 * red + 0.7152 * green + 0.0722 * blue

    high, low = sorted((light(one), light(two)), reverse=True)
    return (high + 0.05) / (low + 0.05)


def palette(colours: dict[str, str]) -> dict[str, Rgb]:
    """The business's colours, with the text colour replaced if it can't be read on the dark one."""
    chosen = {name: rgb(colours.get(name, default)) for name, default in DEFAULT_COLOURS.items()}
    if contrast(chosen["text"], chosen["dark"]) < READABLE:
        chosen["text"] = max(((255, 255, 255), (0, 0, 0)), key=lambda c: contrast(c, chosen["dark"]))
    return chosen


@lru_cache(maxsize=64)
def font(name: str, size: int) -> ImageFont.FreeTypeFont:
    return ImageFont.truetype(FONTS / name, size)


@lru_cache(maxsize=2048)
def has_letter(letter: str) -> bool:
    # The simple layout looks up one letter at a time; a letter the font lacks is drawn as its "missing" box
    plain = ImageFont.truetype(FONTS / REGULAR, 40, layout_engine=ImageFont.Layout.BASIC)
    drawn, missing = plain.getmask(letter), plain.getmask("\U0010fffe")
    return (drawn.size, bytes(drawn)) != (missing.size, bytes(missing))


def clean(text: str) -> str:
    """One line, with only characters the font can draw."""
    text = " ".join(unicodedata.normalize("NFC", text).translate(SAME_LOOK).split())
    unknown = {c for c in text if unicodedata.category(c) != "Cf" and not has_letter(c)}
    if unknown:
        raise SlideError(f"the slide font can't draw {' '.join(sorted(unknown))}. Remove it from the text.")
    if any("\u0900" <= c <= "\u0dff" for c in text) and not (features.check("raqm") and features.check("fribidi")):
        raise SlideError("this computer can't join Hindi or Marathi letters. Install the fribidi library.")
    return text


def wrap(text: str, face: ImageFont.FreeTypeFont, width: int) -> list[str]:
    lines = []
    for word in text.split():
        if lines and face.getlength(f"{lines[-1]} {word}") <= width:
            lines[-1] += f" {word}"
        else:
            lines.append(word)
    return lines


def fit(text: str, name: str, sizes: range, width: int, max_lines: int) -> tuple[ImageFont.FreeTypeFont, list[str]]:
    """The largest size at which the text fits."""
    for size in sizes:
        face = font(name, size)
        lines = wrap(text, face, width)
        if len(lines) <= max_lines and all(face.getlength(line) <= width for line in lines):
            return face, lines
    raise SlideError(f'"{text[:40]}..." is too long. Shorten it.')


def shade(image: Image.Image, dark: Rgb, text_top: int) -> Image.Image:
    """Darken the photo behind the text, and a little behind the logo, so both are readable on any photo."""
    start, solid = text_top - 320, text_top - 50
    column = Image.new("L", (1, HEIGHT))
    for y in range(HEIGHT):
        if y >= solid:
            strength = 205 + 40 * (y - solid) / (HEIGHT - solid)
        else:
            behind_text = 205 * max(0, (y - start) / (solid - start)) ** 1.4 if y > start else 0
            strength = max(behind_text, 150 * max(0, 1 - y / 300))
        column.putpixel((0, y), round(strength))
    return Image.composite(Image.new("RGB", SIZE, dark), image, column.resize(SIZE))


def logo_mark(logo: Image.Image) -> Image.Image:
    """The logo in its final size. A dark one gets a white plate, because the photo behind it is darkened."""
    logo = logo.convert("RGBA")
    logo = logo.crop(logo.getchannel("A").getbbox())
    logo = ImageOps.contain(logo, LOGO_BOX, Image.Resampling.LANCZOS)
    alpha = logo.getchannel("A")
    see_through = alpha.getextrema()[0] < 255
    is_light = ImageStat.Stat(logo.convert("L"), mask=alpha.point(lambda a: 255 if a > 127 else 0)).mean[0] > 150
    if see_through and is_light:
        return logo
    pad = 18
    mark = Image.new("RGBA", (logo.width + 2 * pad, logo.height + 2 * pad), (255, 255, 255, 0))
    ImageDraw.Draw(mark).rounded_rectangle([0, 0, mark.width - 1, mark.height - 1], radius=20, fill="white")
    mark.alpha_composite(logo, (pad, pad))
    return mark


def draw_slide(
    headline: str, body: str, look: Look, photo: Image.Image | None = None, number: int = 1, total: int = 1
) -> Image.Image:
    """One finished slide. Without a photo, the background is the brand colour."""
    colours = palette(look.colours)
    headline, body = clean(headline), clean(body)
    if not headline:
        raise SlideError("it needs a headline.")

    big, headline_lines = fit(headline, BOLD, range(88 if number == 1 else 74, 43, -4), TEXT_WIDTH, 4)
    small, body_lines = fit(body, REGULAR, range(42, 29, -2), TEXT_WIDTH, 6)
    big_step, small_step = round(big.size * 1.2), round(small.size * 1.45)

    # From the bottom up, so the text always ends at the same place
    body_top = FOOTER - 65 - small_step * len(body_lines)
    headline_top = body_top - (24 if body_lines else 0) - big_step * len(headline_lines)

    if photo:
        # Slightly above the middle: faces are there, and the text covers the bottom
        image = ImageOps.fit(photo.convert("RGB"), SIZE, Image.Resampling.LANCZOS, centering=(0.5, 0.4))
    else:
        image = Image.new("RGB", SIZE, colours["primary"])
    image = shade(image, colours["dark"], headline_top)
    draw = ImageDraw.Draw(image)

    if look.logo:
        mark = logo_mark(look.logo)
        image.paste(mark, (WIDTH - MARGIN - mark.width, MARGIN - 10), mark)  # top right
    else:
        face, [name] = fit(clean(look.name), BOLD, range(38, 11, -2), TEXT_WIDTH, 1)
        draw.text((MARGIN, MARGIN + 30), name, font=face, fill=colours["text"], anchor="ls")

    draw.rectangle([MARGIN, headline_top - 32, MARGIN + 110, headline_top - 23], fill=colours["accent"])
    for lines, face, step, top in (
        (headline_lines, big, big_step, headline_top),
        (body_lines, small, small_step, body_top),
    ):
        for row, line in enumerate(lines):
            draw.text((MARGIN, top + row * step + face.size), line, font=face, fill=colours["text"], anchor="ls")

    if total > 1:
        muted = tuple((t + d) // 2 for t, d in zip(colours["text"], colours["dark"], strict=True))
        for dot in range(total):
            x = MARGIN + 9 + dot * 32
            draw.ellipse([x - 8, FOOTER - 8, x + 8, FOOTER + 8], fill=colours["accent"] if dot == number - 1 else muted)
    if look.contact and number == total:
        draw_contact(draw, clean(look.contact), colours, WIDTH - 2 * MARGIN - 32 * total - 70)
    return image


def draw_contact(
    draw: ImageDraw.ImageDraw, contact: str, colours: dict[str, Rgb], width: int,
    middle: int = FOOTER, left: int | None = None,
) -> None:  # fmt: skip
    """In a coloured label, at the right side unless left is given."""
    face, [line] = fit(contact, BOLD, range(34, 15, -2), width, 1)
    length = round(face.getlength(line)) + 56
    left = WIDTH - MARGIN - length if left is None else left
    draw.rounded_rectangle([left, middle - 34, left + length, middle + 34], radius=34, fill=colours["accent"])
    ink = max((colours["dark"], colours["text"]), key=lambda c: contrast(c, colours["accent"]))
    draw.text((left + length / 2, middle), line, font=face, fill=ink, anchor="mm")


def draw_slides(
    texts: Sequence[tuple[str, str]], look: Look, photos: Sequence[Image.Image | None]
) -> list[Image.Image]:
    """All slides of one post. A problem says which slide it is on."""
    slides = []
    for number, ((headline, body), photo) in enumerate(zip(texts, photos, strict=True), start=1):
        try:
            slides.append(draw_slide(headline, body, look, photo, number, len(texts)))
        except SlideError as error:
            raise SlideError(f"Slide {number}: {error}") from error
    return slides
