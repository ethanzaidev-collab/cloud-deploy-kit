"""Turn a take into a film: ../_video/.venv/bin/python tools/demo/build.py TAKE OUT.mp4 [OTHER_TAKE]

With OTHER_TAKE, the last scene comes from there: record.py OTHER_TAKE --last-scene.

Real time everywhere, except that waiting for the model or for a long command is cut to a moment,
and that nothing was filmed between two scenes. Needs the package imageio-ffmpeg.
"""

import json
import subprocess
import sys
from pathlib import Path

import imageio_ffmpeg

KEEP = 1.4  # seconds of waiting that stay in, for each wait
take, out = Path(sys.argv[1]), Path(sys.argv[2])
out.parent.mkdir(parents=True, exist_ok=True)


def read(folder: Path) -> tuple[list[dict], list[dict]]:
    data = json.loads((folder / "frames.json").read_text())
    return [frame | {"path": (folder / "frames" / frame["file"]).resolve()} for frame in data["frames"]], data["marks"]


frames, marks = read(take)
if len(sys.argv) > 3:
    cut = [mark for mark in marks if mark.get("drop")][2]["from"]  # nothing was filmed while the stack was set up for the drills
    frames, marks = [f for f in frames if f["t"] <= cut], [m for m in marks if m["to"] <= cut]
    last_frames, last_marks = read(Path(sys.argv[3]))
    marks += [{"from": cut, "to": last_frames[0]["t"], "drop": True}, *(m for m in last_marks if m["from"] > last_frames[0]["t"])]
    frames.append(frames[-1] | {"t": cut})
    frames += last_frames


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
        lines += [f"file '{this['path']}'", f"duration {span:.4f}"]
        total += span
lines.append(f"file '{frames[-1]['path']}'")
(take / "list.txt").write_text("\n".join(lines) + "\n")
waits = [round(m["to"] - m["from"], 1) for m in marks if not m.get("drop")]
print(f"film {total:.1f} s; waits, seconds: {waits}")
colours = "fps=30,crop=1920:1080:0:0,scale=1920:1080:in_color_matrix=bt601:out_color_matrix=bt709:in_range=pc:out_range=tv,format=yuv420p"
bt709 = ["-color_range", "tv", "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709"]
command = [imageio_ffmpeg.get_ffmpeg_exe(), "-y", "-hide_banner", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", str(take / "list.txt")]
command += ["-t", f"{total:.3f}", "-vf", colours, *bt709, "-c:v", "libx264", "-preset", "medium", "-crf", "20", "-movflags", "+faststart", "-an", str(out)]
subprocess.run(command, check=True)
print(out, f"{out.stat().st_size / 1e6:.1f} MB")
