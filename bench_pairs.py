"""Where the time goes when the compare view asks for its groups.

The /cph/pairs route does four expensive things: it parses the saved index,
parses the pairs index, walks the whole output directory, and opens every
image to read its size. This script times each of them against the real
output directory, so the optimisation targets the real bottleneck instead of
a guess. It also warms the size cache as a side effect.

Run with the ComfyUI interpreter:
  <install>\\.venv\\Scripts\\python.exe bench_pairs.py
"""

import time

from bench_common import load_saver, output_dir

saver = load_saver()


def timed(label, fn):
    start = time.perf_counter()
    value = fn()
    return label, time.perf_counter() - start, value


results = []

label, seconds, index = timed("读 index.jsonl", lambda: saver._read_jsonl(saver.saved_index_path()))
results.append((label, seconds, len(index)))

label, seconds, pairs = timed("读 pairs.jsonl", saver.read_pairs)
results.append((label, seconds, len(pairs)))

label, seconds, originals = timed("扫原图目录", saver.scan_originals)
results.append((label, seconds, len(originals)))

label, seconds, groups = timed("compare_groups", saver.compare_groups)
results.append((label, seconds, len(groups)))

label, seconds, merged = timed("merge_scanned (扫整个输出目录)", lambda: saver.merge_scanned(groups))
results.append((label, seconds, len(merged)))

variants = sum(len(group.get("variants") or []) for group in merged)
sized = sum(
    1
    for group in merged
    for variant in group.get("variants") or []
    if variant.get("width") is None
)

print(f"输出目录 {output_dir()}")
print("分段耗时：")
for label, seconds, count in results:
    print(f"  {label:<34} {seconds:7.2f}s  ({count} 条)")
print(f"  {'合计':<34} {sum(s for _, s, _ in results):7.2f}s")
print()
print(f"分组数 {len(merged)} · 生成图 {variants} · 缺尺寸需要现读 {sized}")
