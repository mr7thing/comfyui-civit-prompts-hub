"""What it costs to open an image file.

The size cache in saver.py exists because opening the originals was the slow
part of the compare view. This measures it: the same files, opened once and
then again.

The point of the second pass: the difference between "opening a file" and
"parsing an image header". Opening a cold file on this machine costs tens
of milliseconds; the second time the same file is opened it costs almost
nothing. So the fix is a cache, not a faster parser.

Run with the ComfyUI interpreter:
  <install>\\.venv\\Scripts\\python.exe bench_images.py
"""

import json
import os
import struct
import time

from bench_common import load_saver, output_dir

saver = load_saver()
root = output_dir()

rows = []
for entry in saver._read_jsonl(saver.saved_index_path()):
    run_id = entry.get("runId")
    image_file = entry.get("imageFile")
    if entry.get("id") is None or not run_id or not image_file:
        continue
    path = root / saver.RUN_PREFIX / run_id / image_file
    if path.is_file():
        rows.append(path)

print(f"可用原图 {len(rows)} 张")


def manual_size(path):
    """Read the PNG/JPEG header by hand -- no PIL."""
    with open(path, "rb") as handle:
        head = handle.read(24)
        if head[:8] == b"\x89PNG\r\n\x1a\n":
            width, height = struct.unpack(">II", head[16:24])
            return width, height
        if head[:2] == b"\xff\xd8":
            handle.seek(2)
            while True:
                marker = handle.read(2)
                if len(marker) < 2 or marker[0] != 0xFF:
                    break
                size = struct.unpack(">H", handle.read(2))[0]
                if 0xC0 <= marker[1] <= 0xCF and marker[1] not in (0xC4, 0xC8, 0xCC):
                    data = handle.read(5)
                    height, width = struct.unpack(">HH", data[1:5])
                    return width, height
                handle.seek(size - 2, os.SEEK_CUR)
        return None, None


def pil_size(path):
    from PIL import Image

    with Image.open(path) as image:
        return image.width, image.height


def measure(label, paths, fn):
    if not paths:
        return
    start = time.perf_counter()
    for path in paths:
        fn(path)
    elapsed = time.perf_counter() - start
    print(f"  {label:<34} {elapsed:7.3f}s  ({elapsed / len(paths) * 1000:6.2f} ms/张)")


half = len(rows) // 2
measure("手工读头（冷）", rows[half:], manual_size)
measure("PIL Image.open（冷）", rows[:half], pil_size)
measure("PIL Image.open（同一批，再来一次）", rows[:half], pil_size)
measure("手工读头（同一批，再来一次）", rows[half:], manual_size)
