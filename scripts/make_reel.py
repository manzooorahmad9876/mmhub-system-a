"""Render a 1080x1920 text reel from a list of slides."""
import subprocess, tempfile
from pathlib import Path
from PIL import Image, ImageDraw, ImageFont

FONT = str(Path(__file__).resolve().parent.parent / "assets" / "Poppins-Bold.ttf")
THEMES = [((18, 24, 64), (92, 36, 130)), ((6, 60, 66), (10, 24, 40)), ((110, 30, 50), (30, 16, 48))]
SECONDS = 3


def wrap(draw, text, font, width):
    lines, line = [], ""
    for word in text.split():
        trial = f"{line} {word}".strip()
        if line and draw.textlength(trial, font=font) > width:
            lines.append(line)
            line = word
        else:
            line = trial
    return lines + [line]


def slide(text, handle, theme, index, total, path):
    top, bottom = THEMES[theme % len(THEMES)]
    strip = Image.new("RGB", (1, 1920))
    for y in range(1920):
        strip.putpixel((0, y), tuple(int(a + (b - a) * y / 1919) for a, b in zip(top, bottom)))
    img = strip.resize((1080, 1920))
    draw = ImageDraw.Draw(img)
    for size in range(96, 39, -4):
        font = ImageFont.truetype(FONT, size)
        lines = wrap(draw, text, font, 860)
        if len(lines) <= 6 and all(draw.textlength(l, font=font) <= 860 for l in lines):
            break
    y = 900 - len(lines) * size * 0.7
    for line in lines:
        draw.text((540, y), line, font=font, fill="white", anchor="ma")
        y += size * 1.4
    small = ImageFont.truetype(FONT, 38)
    draw.text((540, 1500), handle, font=small, fill=(230, 230, 240), anchor="ma")
    for i in range(total):
        x = 540 - total * 40 + i * 80
        draw.rounded_rectangle([x + 10, 330, x + 70, 342], 6, fill="white" if i <= index else (130, 120, 150))
    img.save(path)


def render(slides, handle, theme, out):
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        cmd, chains = ["ffmpeg", "-y", "-loglevel", "error"], []
        for i, text in enumerate(slides):
            png = Path(tmp) / f"{i}.png"
            slide(text, handle, theme, i, len(slides), png)
            cmd += ["-loop", "1", "-framerate", "30", "-t", str(SECONDS), "-i", str(png)]
            chains.append(f"[{i}:v]fade=t=in:d=0.25,setsar=1[v{i}]")
        cmd += ["-f", "lavfi", "-i", "anullsrc=r=44100:cl=stereo"]
        joined = "".join(f"[v{i}]" for i in range(len(slides)))
        chains.append(f"{joined}concat=n={len(slides)}:v=1:a=0,format=yuv420p[v]")
        cmd += ["-filter_complex", ";".join(chains), "-map", "[v]", "-map", f"{len(slides)}:a",
                "-c:v", "libx264", "-c:a", "aac", "-shortest", "-movflags", "+faststart", str(out)]
        subprocess.run(cmd, check=True)
