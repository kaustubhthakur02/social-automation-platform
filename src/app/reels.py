"""Makes a Reel: the scenes of a post as a vertical video, with moving photos, text and music. No AI and no database.

Pillow draws every frame, and FFmpeg turns the frames and the music into an MP4 that Instagram and Facebook accept:
https://developers.facebook.com/docs/instagram-platform/instagram-graph-api/reference/ig-user/media
"""

import subprocess
import tempfile
import threading
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path

from PIL import Image, ImageDraw, ImageOps

from app.slides import (
    BOLD,
    MARGIN,
    REGULAR,
    Look,
    Rgb,
    SlideError,
    clean,
    draw_contact,
    fit,
    logo_mark,
    palette,
)

SIZE = WIDTH, HEIGHT = 1080, 1920
FPS = 30
# Instagram and Facebook put their own buttons and captions over the top, the right side and the bottom
LOGO_TOP = 250
TEXT_BOTTOM = 1420
TEXT_WIDTH = 840

ZOOM = 1.1  # how far a photo moves closer, or away, during its scene
FADE = 0.5  # seconds in which one photo changes into the next
TEXT_FADE = 0.3
RISE = 36  # the text moves up a little while it appears
SCENE_SECONDS = 4, 8  # so five scenes always take 20 to 40 seconds

MUSIC_SECONDS = 60  # longer than any Reel
AUDIO = ("-ar", "48000", "-ac", "2", "-c:a", "aac", "-b:a", "128k")
MUSIC_FORMATS = "mp3,mov,wav,flac,ogg,aac"  # mov is also MP4 and M4A
TIMEOUT = 600

one_at_a_time = threading.Lock()  # two videos at once could fill the server's memory


class ReelError(SlideError):
    """The message is shown to the admin."""


@dataclass(frozen=True)
class Scene:
    photo: Image.Image  # larger than the video, so there is room to move
    words: Image.Image  # transparent, with only the text
    top: int
    seconds: float


def reading_time(headline: str, body: str) -> float:
    shortest, longest = SCENE_SECONDS
    return min(longest, max(shortest, 1.5 + len(f"{headline} {body}".split()) / 3.5))


def shade(image: Image.Image, dark: Rgb, text_top: int) -> Image.Image:
    """Darken the photo behind the logo and the text, and keep the rest clear."""
    scale = image.height / HEIGHT
    column = Image.new("L", (1, image.height))
    for row in range(image.height):
        y = row / scale
        logo = 140 * max(0, 1 - y / 650)
        if y < text_top - 40:
            text = 200 * max(0, 1 - (text_top - 40 - y) / 340) ** 1.4
        else:
            text = 200 - 80 * max(0, (y - TEXT_BOTTOM) / (HEIGHT - TEXT_BOTTOM))
        column.putpixel((0, row), round(max(logo, text)))
    return Image.composite(Image.new("RGB", image.size, dark), image, column.resize(image.size))


def draw_words(headline: str, body: str, colours: dict[str, Rgb], contact: str) -> Image.Image:
    """The text of one scene. contact is only for the last one."""
    headline, body = clean(headline), clean(body)
    if not headline:
        raise ReelError("it needs a headline.")
    big, headline_lines = fit(headline, BOLD, range(92, 47, -4), TEXT_WIDTH, 5)
    small, body_lines = fit(body, REGULAR, range(48, 35, -2), TEXT_WIDTH, 6)
    big_step, small_step = round(big.size * 1.2), round(small.size * 1.45)
    headline_top = 40
    body_top = headline_top + big_step * len(headline_lines) + 24
    bottom = body_top + small_step * len(body_lines)
    height = bottom + (120 if contact else 10)

    # Transparent, but already in the text's colour: otherwise the letters get dark edges
    image = Image.new("RGBA", (TEXT_WIDTH + 20, height), (*colours["text"], 0))
    draw = ImageDraw.Draw(image)
    draw.rectangle([0, 0, 110, 9], fill=colours["accent"])
    for lines, face, step, top in (
        (headline_lines, big, big_step, headline_top),
        (body_lines, small, small_step, body_top),
    ):
        for row, line in enumerate(lines):
            draw.text((0, top + row * step + face.size), line, font=face, fill=colours["text"], anchor="ls")
    if contact:
        draw_contact(draw, clean(contact), colours, TEXT_WIDTH - 60, middle=bottom + 70, left=0)
    return image


def draw_scene(headline: str, body: str, look: Look, photo: Path | None, last: bool) -> Scene:
    colours = palette(look.colours)
    words = draw_words(headline, body, colours, look.contact if last else "")
    top = TEXT_BOTTOM - words.height
    large = round(WIDTH * ZOOM), round(HEIGHT * ZOOM)
    if photo:
        with Image.open(photo) as file:
            image = ImageOps.fit(file.convert("RGB"), large, Image.Resampling.LANCZOS, centering=(0.5, 0.4))
    else:
        image = Image.new("RGB", large, colours["primary"])
    return Scene(shade(image, colours["dark"], top), words, top, reading_time(headline, body))


def draw_mark(look: Look) -> Image.Image:
    """The logo, or the business's name. It stays still during the whole Reel."""
    if look.logo:
        return logo_mark(look.logo)
    colour = palette(look.colours)["text"]
    face, [name] = fit(clean(look.name), BOLD, range(42, 11, -2), WIDTH - 2 * MARGIN, 1)
    image = Image.new("RGBA", (round(face.getlength(name)) + 4, face.size * 2), (*colour, 0))
    ImageDraw.Draw(image).text((0, round(face.size * 1.4)), name, font=face, fill=colour, anchor="ls")
    return image


def moving(scene: Scene, seconds: float, closer: bool) -> Image.Image:
    """The photo at this moment. It keeps moving while the next one takes over."""
    done = seconds / (scene.seconds + FADE)
    zoom = 1 + (ZOOM - 1) * (done if closer else 1 - done)
    width, height = scene.photo.size
    side, edge = width * (1 - 1 / zoom) / 2, height * (1 - 1 / zoom) / 2
    # The edges are fractions of a pixel, so slow movement doesn't shake
    return scene.photo.resize(SIZE, Image.Resampling.BILINEAR, box=(side, edge, width - side, height - edge))


def write_words(frame: Image.Image, scene: Scene, seconds: float, first: bool, last: bool) -> None:
    """The text comes in after the photo. In the first scene it is there at once: that frame is the Reel's cover."""
    shown = 1.0 if first else min(1, max(0, (seconds - FADE / 2) / TEXT_FADE))
    left = 1.0 if last else min(1, max(0, (scene.seconds - seconds) / TEXT_FADE))
    strength = min(shown, left)
    if strength <= 0:
        return
    alpha = scene.words.getchannel("A")
    if strength < 1:
        alpha = alpha.point(lambda a: round(a * strength))
    frame.paste(scene.words, (MARGIN, scene.top + round(RISE * (1 - shown) ** 2)), alpha)


def frames(scenes: Sequence[Scene], mark: Image.Image, mark_left: int) -> Iterator[Image.Image]:
    for number, scene in enumerate(scenes):
        for n in range(round(scene.seconds * FPS)):
            seconds = n / FPS
            frame = moving(scene, seconds, closer=number % 2 == 0)
            if number and seconds < FADE:
                before = scenes[number - 1]
                old = moving(before, before.seconds + seconds, closer=number % 2 == 1)
                frame = Image.blend(old, frame, seconds / FADE)
            write_words(frame, scene, seconds, first=number == 0, last=number == len(scenes) - 1)
            frame.paste(mark, (mark_left, LOGO_TOP), mark)
            yield frame


def ffmpeg(*options: str) -> list[str]:
    return ["ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin", "-y", *options]


def encode(pictures: Iterator[Image.Image], seconds: float, music: Path | None, target: Path) -> None:
    sound = ["-stream_loop", "-1", "-i", str(music)] if music else ["-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo"]
    command = ffmpeg(
        "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{WIDTH}x{HEIGHT}", "-r", str(FPS), "-i", "pipe:0",
        *sound,
        "-map", "0:v", "-map", "1:a", "-t", f"{seconds:.3f}",
        "-af", f"afade=t=in:d=0.3,afade=t=out:st={seconds - 1.5:.3f}:d=1.5",
        "-vf", "scale=out_color_matrix=bt709:out_range=tv,format=yuv420p",
        "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709",
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-maxrate", "12M", "-bufsize", "12M",
        "-g", str(2 * FPS), "-bf", "0", "-threads", "2",
        *AUDIO,
        "-use_editlist", "0", "-movflags", "+faststart", "-f", "mp4", str(target),
    )  # fmt: skip
    with tempfile.TemporaryFile() as errors:
        try:
            process = subprocess.Popen(command, stdin=subprocess.PIPE, stderr=errors)
        except FileNotFoundError as error:
            raise ReelError("FFmpeg is not installed on this computer.") from error
        too_slow = threading.Timer(TIMEOUT, process.kill)
        too_slow.start()
        try:
            for picture in pictures:
                process.stdin.write(picture.tobytes())
            process.stdin.close()
            process.wait()
        except BrokenPipeError:  # FFmpeg stopped; its message says why
            process.wait()
        finally:
            too_slow.cancel()
            process.kill()  # only matters when drawing a frame failed
            process.wait()
        if process.returncode:
            errors.seek(0)
            message = errors.read().decode(errors="replace").strip()[-300:]
            raise ReelError(f"The video could not be made. FFmpeg: {message or 'it was stopped'}")


def make_reel(
    texts: Sequence[tuple[str, str]], look: Look, photos: Sequence[Path | None], music: Path | None, target: Path
) -> None:
    """Write the finished video to target. A problem with a text says which scene it is in."""
    with one_at_a_time:
        scenes = []
        for number, ((headline, body), photo) in enumerate(zip(texts, photos, strict=True), start=1):
            try:
                scenes.append(draw_scene(headline, body, look, photo, last=number == len(texts)))
            except SlideError as error:
                raise ReelError(f"Scene {number}: {error}") from error
        mark = draw_mark(look)
        seconds = sum(round(scene.seconds * FPS) for scene in scenes) / FPS
        left = WIDTH - MARGIN - mark.width if look.logo else MARGIN
        try:
            encode(frames(scenes, mark, left), seconds, music, target)
        except BaseException:
            target.unlink(missing_ok=True)  # half a video
            raise


def convert_music(filename: str, data: bytes, target: Path) -> None:
    """Save the first minute, always equally loud, in the format the Reels use."""
    with tempfile.NamedTemporaryFile() as source:
        source.write(data)
        source.flush()
        command = ffmpeg(
            "-format_whitelist", MUSIC_FORMATS, "-protocol_whitelist", "file", "-i", source.name,
            "-map", "0:a:0", "-map_metadata", "-1", "-t", str(MUSIC_SECONDS), "-af", "loudnorm=I=-16:TP=-1.5",
            *AUDIO, "-f", "ipod", str(target),
        )  # fmt: skip
        try:
            subprocess.run(command, check=True, capture_output=True, timeout=TIMEOUT)
        except FileNotFoundError as error:
            raise ReelError("FFmpeg is not installed on this computer.") from error
        except subprocess.SubprocessError as error:
            target.unlink(missing_ok=True)
            raise ReelError(f"{filename} can't be read. Use an MP3, M4A or WAV file.") from error
