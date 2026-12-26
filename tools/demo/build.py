"""Turn a take into a film: ../_video/.venv/bin/python tools/demo/build.py TAKE OUT.mp4

Real time everywhere, except that waiting for the model is cut to a moment, and that nothing was
filmed between two scenes. Needs the package imageio-ffmpeg.
"""

import json
import subprocess
import sys
from pathlib import Path

import imageio_ffmpeg

KEEP = 1.4  # seconds of waiting that stay in, for each question
take, out = Path(sys.argv[1]), Path(sys.argv[2])
out.parent.mkdir(parents=True, exist_ok=True)
data = json.loads((take / "frames.json").read_text())
frames, marks = data["frames"], data["marks"]


def squeezed(a: float, b: float) -> float:
    """How long the stretch from a to b is on the film."""
    length = b - a
    for mark in marks:
        whole = mark["to"] - mark["from"]
        overlap = max(0.0, min(b, mark["to"]) - max(a, mark["from"]))
        if mark.get("drop"):
            length -= overlap
        elif overlap and whole > KEEP:
            length -= overlap * (1 - KEEP / whole)
    return length


lines, total = ["ffconcat version 1.0"], 0.0
for this, following in zip(frames, frames[1:], strict=False):
    span = squeezed(this["t"], following["t"])
    if span > 0:
        lines += [f"file '{(take / 'frames' / this['file']).resolve()}'", f"duration {span:.4f}"]
        total += span
lines.append(f"file '{(take / 'frames' / frames[-1]['file']).resolve()}'")
(take / "list.txt").write_text("\n".join(lines) + "\n")
waits = [round(m["to"] - m["from"], 1) for m in marks if not m.get("drop")]
print(f"film {total:.1f} s; waits for the model, seconds: {waits}")
colours = "fps=30,crop=1920:1080:0:0,scale=1920:1080:in_color_matrix=bt601:out_color_matrix=bt709:in_range=pc:out_range=tv,format=yuv420p"
bt709 = ["-color_range", "tv", "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709"]
command = [imageio_ffmpeg.get_ffmpeg_exe(), "-y", "-hide_banner", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", str(take / "list.txt")]
command += ["-t", f"{total:.3f}", "-vf", colours, *bt709, "-c:v", "libx264", "-preset", "medium", "-crf", "20", "-movflags", "+faststart", "-an", str(out)]
subprocess.run(command, check=True)
print(out, f"{out.stat().st_size / 1e6:.1f} MB")
