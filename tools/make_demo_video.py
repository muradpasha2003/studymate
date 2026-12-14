#!/usr/bin/env python3
"""Turn docs/demo-transcript.txt into a 60-second video, so a recording exists
even if the live demo fails on the day.

    python demo.py --speed 60 --transcript docs/demo-transcript.txt
    python tools/make_demo_video.py            # -> docs/demo-fallback.mp4

Needs Pillow and ffmpeg. Arabic lines are replaced with a note: the terminal font
here has no Arabic shaping, and a garbled line in a fallback video is worse than
an honest placeholder.
"""
from __future__ import annotations

import argparse
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parent.parent
FONT = "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf"
FONT_BOLD = "/usr/share/fonts/truetype/dejavu/DejaVuSansMono-Bold.ttf"

BG = (13, 17, 23)
BAR = (22, 27, 34)
FG = (201, 209, 217)
DIM = (139, 148, 158)
GREEN = (74, 222, 128)
RED = (248, 113, 113)
CYAN = (88, 166, 255)
AMBER = (251, 191, 36)

W, H = 1280, 720
FPS = 15
DURATION = 62
MAX_LINES = 28


def wrap(line: str, width: int = 116) -> list[str]:
    if len(line) <= width:
        return [line]
    out, cur = [], ""
    for word in line.split(" "):
        if len(cur) + len(word) + 1 > width:
            out.append(cur)
            cur = "    " + word
        else:
            cur = f"{cur} {word}".strip()
    out.append(cur)
    return out


def colour(line: str) -> tuple[int, int, int]:
    if "[PASS]" in line:
        return GREEN
    if "[FAIL]" in line:
        return RED
    if line.startswith("=="):
        return CYAN
    if "ALERT" in line:
        return AMBER
    if line.startswith("[1/5]") or line.startswith("[2/5]") or line.startswith("[3/5]") \
            or line.startswith("[4/5]") or line.startswith("[5/5]"):
        return CYAN
    if "checks passed" in line:
        return GREEN
    return FG


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--transcript", default=str(ROOT / "docs" / "demo-transcript.txt"))
    ap.add_argument("--out", default=str(ROOT / "docs" / "demo-fallback.mp4"))
    ap.add_argument("--title", default="Study Mate - backend + MQTT + device, end to end")
    args = ap.parse_args()

    raw = Path(args.transcript).read_text(encoding="utf-8").splitlines()
    lines: list[str] = []
    for line in raw:
        if re.search(r"[\u0600-\u06FF]", line):
            line = "    (Arabic recommendation printed here - see README-AR.md)"
        lines.extend(wrap(line))
    if not lines:
        raise SystemExit("empty transcript")

    font = ImageFont.truetype(FONT, 17)
    font_small = ImageFont.truetype(FONT, 15)
    font_bold = ImageFont.truetype(FONT_BOLD, 18)
    line_h = 22
    tmp = Path(tempfile.mkdtemp(prefix="studymate-video-"))
    total_frames = FPS * DURATION
    reveal_start, reveal_end = int(0.06 * total_frames), int(0.88 * total_frames)
    per = max(1, (reveal_end - reveal_start) // max(1, len(lines)))

    for f in range(total_frames):
        shown = len(lines) if f >= reveal_end else max(0, (f - reveal_start) // per)
        img = Image.new("RGB", (W, H), BG)
        d = ImageDraw.Draw(img)
        d.rectangle([0, 0, W, 44], fill=BAR)
        d.text((22, 13), args.title, font=font_bold, fill=FG)
        d.text((W - 190, 15), "python demo.py", font=font_small, fill=DIM)
        visible = lines[max(0, shown - MAX_LINES):shown]
        y = 66
        for line in visible:
            d.text((22, y), line, font=font, fill=colour(line))
            y += line_h
        if f % FPS < FPS // 2:
            d.rectangle([24, y + 4, 34, y + 18], fill=GREEN)
        d.rectangle([0, H - 34, W, H], fill=BAR)
        pct = int(100 * f / total_frames)
        d.text((22, H - 26), f"{pct}%", font=font_small, fill=DIM)
        footer = "broker + backend + device sim + vision sim"
        w = d.textlength(footer, font=font_small)
        d.text((W - w - 22, H - 26), footer, font=font_small, fill=DIM)
        d.rectangle([0, H - 36, int(W * f / total_frames), H - 34], fill=CYAN)
        img.save(tmp / f"f{f:04d}.png")

    cmd = ["ffmpeg", "-y", "-loglevel", "error", "-framerate", str(FPS),
           "-i", str(tmp / "f%04d.png"), "-c:v", "libx264", "-preset", "medium",
           "-pix_fmt", "yuv420p", "-crf", "23", args.out]
    r = subprocess.run(cmd)
    shutil.rmtree(tmp, ignore_errors=True)
    if r.returncode != 0:
        raise SystemExit("ffmpeg failed")
    size = Path(args.out).stat().st_size / 1e6
    print(f"wrote {args.out} ({size:.1f} MB, {DURATION}s, {len(lines)} lines)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
