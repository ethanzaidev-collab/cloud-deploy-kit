"""Stills of a take on one sheet, one every few seconds: python3 tools/demo/sheet.py TAKE [SECONDS]  (needs Pillow)"""

import json
import sys
from pathlib import Path

from PIL import Image

take, every = Path(sys.argv[1]), float(sys.argv[2]) if len(sys.argv) > 2 else 5.0
frames = json.loads((take / "frames.json").read_text())["frames"]
start, end = frames[0]["t"], frames[-1]["t"]
picks = [max((f for f in frames if f["t"] <= start + n * every), key=lambda f: f["t"]) for n in range(int((end - start) / every) + 1)]
sheet = Image.new("RGB", (4 * 640, -(-len(picks) // 4) * 361), "white")
for number, frame in enumerate(picks):
    sheet.paste(Image.open(take / "frames" / frame["file"]).resize((640, 361)), (number % 4 * 640, number // 4 * 361))
sheet.save(take / "sheet.jpg", quality=88)
print(len(picks), "stills")
