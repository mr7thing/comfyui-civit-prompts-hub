"""Saving Civitai originals: image, embedded workflow, metadata, manifest.

Naming is the link between the Civitai side and the newly generated images, so
every file of a single source image shares one stem: ``<id>_<hash>``.
"""

import hashlib
import json
import os
import re
import time
from pathlib import Path

from . import civitai, config
from .meta import parse_image

IMAGE_EXTS = frozenset({".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp"})


def source_page_url(item_id, host=None):
    """The page a human should open for this item.

    Civitai keeps the mature library on a second domain and redirects there
    from the main site, so a link pointing straight at the configured host
    saves that extra hop. The CDN url stays in the record as the direct
    media link.
    """
    if item_id is None:
        return ""
    base = (host or config.get_source_host()).rstrip("/")
    return f"{base}/images/{item_id}"


def variant_label(workflow_label="", override=""):
    """A short label for the model/workflow that produced a batch.

    The canvas tab name is the honest answer to "which model was this", so it
    is the default. The user can override it with something shorter.
    """
    text = str(override or "").strip()
    if not text:
        text = str(workflow_label or "").strip()
    text = text.replace("\\", "/").split("/")[-1]
    # "flux_dev.json" reads better as "flux_dev".
    if "." in text:
        text = text.rsplit(".", 1)[0]
    text = re.sub(r"[^\w.-]+", "_", text).strip("_.-")
    return text or "default"


def derive_seed(source_id):
    """A seed that depends only on the source image.

    Two models asked for the same picture must get the same seed, otherwise
    the comparison shows noise instead of the difference between the models.
    """
    digest = hashlib.sha1(str(source_id).encode("utf-8")).hexdigest()
    return int(digest[:8], 16) % 2147483647


def output_root():
    """Where saved originals land.

    Inside ComfyUI, ``folder_paths`` knows the real output directory. The MCP
    server runs as its own process where that import is unavailable, so the
    directory is cached into config.json at plugin load time and used as a
    fallback instead of guessing a path relative to the current directory.
    """
    try:
        from folder_paths import get_output_directory

        return Path(get_output_directory())
    except ImportError:
        pass

    from .config import load_config

    cached = load_config().get("output_dir")
    if cached:
        return Path(cached)

    import os

    env_dir = os.environ.get("CPH_OUTPUT_DIR")
    if env_dir:
        return Path(env_dir)

    return Path.cwd() / "output"


def cache_output_dir():
    """Record ComfyUI's output directory so other processes can find it."""
    try:
        from folder_paths import get_output_directory
    except ImportError:
        return None

    directory = str(get_output_directory())
    from .config import load_config, write_config_value

    if load_config().get("output_dir") != directory:
        write_config_value("output_dir", directory)
    return directory



def safe_stem(record):
    parsed = parse_image(record)
    return parsed["name"]


def new_run_id():
    return time.strftime("%Y%m%d_%H%M%S")


def _unique(path):
    if not path.exists():
        return path
    for index in range(1, 1000):
        candidate = path.with_name(f"{path.stem}_{index}{path.suffix}")
        if not candidate.exists():
            return candidate
    return path.with_name(f"{path.stem}_{int(time.time())}{path.suffix}")


RUN_PREFIX = "civitai"
INDEX_NAME = "index.jsonl"
PAIRS_NAME = "pairs.jsonl"
SIZE_CACHE_NAME = "sizes.json"

# Measured sizes of the files under the output root, keyed by their path
# relative to it: [width, height, mtime_ns, bytes].
#
# Measuring a file means opening it, and the first open of a cold file costs
# tens of milliseconds -- with a few thousand originals that was minutes for
# every compare view (measured: 152s for 3093 groups). An original does not
# change once it is written, so the measurement is kept next to the index and
# only redone when the file itself changed.
_SIZE_CACHE = {}
_SIZE_CACHE_LOADED = False
_SIZE_CACHE_DIRTY = False


def saved_index_path():
    return output_root() / RUN_PREFIX / INDEX_NAME


def pairs_index_path():
    """Where the generated-image records live.

    The originals and the generated images stay where they are; this file is
    the link between them. One line per generated image, keyed by the Civitai
    id it came from.
    """
    return output_root() / RUN_PREFIX / PAIRS_NAME


def relative_to_output(path):
    """Path relative to the output root, with forward slashes.

    Returns None when the path is outside the output root, so a caller can
    refuse to serve it.
    """
    try:
        return Path(path).resolve().relative_to(output_root().resolve()).as_posix()
    except (ValueError, OSError):
        return None


def size_cache_path():
    """Where the measured sizes are kept, next to the indexes."""
    return output_root() / RUN_PREFIX / SIZE_CACHE_NAME


def _size_cache_key(path):
    """The cache key for a file: its path under the output root."""
    try:
        return Path(path).relative_to(output_root()).as_posix()
    except ValueError:
        return str(path)


def load_size_cache():
    """Read the measured sizes from disk, once per process."""
    global _SIZE_CACHE, _SIZE_CACHE_LOADED
    if _SIZE_CACHE_LOADED:
        return _SIZE_CACHE
    _SIZE_CACHE_LOADED = True

    path = size_cache_path()
    if not path.is_file():
        return _SIZE_CACHE
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return _SIZE_CACHE
    if isinstance(data, dict):
        for key, value in data.items():
            if isinstance(value, list) and len(value) >= 4:
                _SIZE_CACHE[key] = [value[0], value[1], value[2], value[3]]
    return _SIZE_CACHE


def save_size_cache():
    """Write the measured sizes back, so the next run does not redo them."""
    global _SIZE_CACHE_DIRTY
    if not _SIZE_CACHE_DIRTY:
        return False

    path = size_cache_path()
    temp = path.with_name(path.name + ".tmp")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with temp.open("w", encoding="utf-8") as handle:
            json.dump(_SIZE_CACHE, handle, ensure_ascii=False)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp, path)
    except OSError:
        return False
    _SIZE_CACHE_DIRTY = False
    return True


def _measure_image(path):
    """The size of an image, read from its header."""
    try:
        from PIL import Image

        with Image.open(path) as image:
            return image.width, image.height
    except Exception:
        return None, None


def image_info(path):
    """(width, height, bytes) of an image on disk.

    Measuring the file is the only honest way to compare "the original" with
    "what my model produced": the sizes Civitai reports describe the upload,
    which is not necessarily what was downloaded.

    The measurement is cached on disk, because opening every original again on
    every compare view cost minutes.
    """
    global _SIZE_CACHE_DIRTY

    cache = load_size_cache()
    key = _size_cache_key(path)
    try:
        stat = os.stat(path)
    except OSError:
        return None, None, None

    cached = cache.get(key)
    if cached and cached[2] == stat.st_mtime_ns and cached[3] == stat.st_size:
        return cached[0], cached[1], cached[3]

    width, height = _measure_image(path)
    cache[key] = [width, height, stat.st_mtime_ns, stat.st_size]
    _SIZE_CACHE_DIRTY = True
    return width, height, stat.st_size


def image_size(path):
    """(width, height) of an image on disk, or (None, None)."""
    width, height, _ = image_info(path)
    return width, height


def _read_jsonl(path):
    """Read a JSON-lines file, skipping lines that are not valid JSON.

    ``utf-8-sig`` rather than ``utf-8``: a BOM at the start of the file
    would otherwise make the first record unreadable, and a silently dropped
    index row is exactly the kind of bug that looks like "the plugin forgot".
    """
    entries = []
    if not path.is_file():
        return entries
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if isinstance(entry, dict):
            entries.append(entry)
    return entries


def saved_ids():
    """Every id saved so far, across all runs.

    The batch runner uses this to skip images whose originals are already on
    disk, so a repeated batch does not regenerate the same things.
    """
    found = {}
    for entry in _read_jsonl(saved_index_path()):
        if entry.get("id") is None:
            continue
        found[str(entry["id"])] = {
            "name": entry.get("name"),
            "runId": entry.get("runId"),
            "savedAt": entry.get("savedAt"),
            "dir": entry.get("dir"),
            "url": entry.get("url"),
            "width": entry.get("width"),
            "height": entry.get("height"),
            "imageFile": entry.get("imageFile"),
            "baseModel": entry.get("baseModel"),
            "prompt": entry.get("prompt"),
        }
    return found


def append_pair(record):
    """Record one generated image so it can be shown next to its original."""
    path = pairs_index_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(record, ensure_ascii=False) + "\n")


def read_pairs():
    return _read_jsonl(pairs_index_path())


def known_stems():
    """stem -> civitai id, for every original that was saved.

    The stem is ``<id>_<hash>``. ComfyUI appends a counter to a generated
    file (``<stem>_00001_.png``), so stripping that counter is enough to
    link the two without any extra bookkeeping.
    """
    stems = {}
    for entry in _read_jsonl(saved_index_path()):
        name = entry.get("name")
        if name and entry.get("id") is not None:
            stems[str(name)] = str(entry["id"])
    return stems


def _strip_counter(stem):
    """The name part before a trailing counter, or None.

    ComfyUI writes ``<name>_00001_``; other tools write ``<name>_0001`` or
    ``<name>_001``. All of them end in a number, so the number is what gets
    peeled off.
    """
    candidate = stem[:-1] if stem.endswith("_") else stem
    head, separator, counter = candidate.rpartition("_")
    if separator and counter.isdigit():
        return head
    return None


def scan_generated():
    """Find generated images by matching their file name against known ids.

    This is the fallback for images the plugin did not record itself — a
    batch run from an older version, a workflow executed by hand, or another
    tool writing into the output directory. The file name still carries the
    source id, so the image still belongs to a group; it just has no model
    label.
    """
    stems = known_stems()
    if not stems:
        return {}

    # Both the full stem and the bare id match, because the two have drifted
    # over time: originals are "<id>_<hash>", while some generated files were
    # named from the id alone.
    wanted = set(stems.keys())
    wanted.update(stems.values())

    root = output_root()
    found = {}
    for dirpath, dirnames, filenames in os.walk(root):
        # The originals live under this directory; they are not generated
        # images, so the walk must not descend into it.
        dirnames[:] = [d for d in dirnames if Path(dirpath, d) != root / RUN_PREFIX]
        for filename in filenames:
            suffix = Path(filename).suffix.lower()
            if suffix not in IMAGE_EXTS:
                continue
            head = _strip_counter(Path(filename).stem)
            if not head or head not in wanted:
                continue
            relative = Path(dirpath).relative_to(root).as_posix()
            found.setdefault(stems.get(head, head), []).append(
                {
                    "file": f"{relative}/{filename}",
                    "stem": head,
                    "variant": "",
                }
            )
    return found


def scan_originals():
    """Map a stem to the original image file that was saved for it.

    The index only learned to record the file name recently, so older runs
    have to be read back off the disk. One pass over the saved runs is enough.
    """
    root = output_root() / RUN_PREFIX
    if not root.is_dir():
        return {}

    found = {}
    for run_dir in root.iterdir():
        if not run_dir.is_dir():
            continue
        for path in run_dir.iterdir():
            if not path.is_file():
                continue
            if path.suffix.lower() not in IMAGE_EXTS:
                continue
            found.setdefault(path.stem, f"{RUN_PREFIX}/{run_dir.name}/{path.name}")
    return found


def compare_groups():
    """Group originals and generated images by Civitai id.

    The output directory keeps the two apart (that is deliberate), so this is
    where they meet: one group per source image, holding the original and
    every variant that was generated from it.
    """
    sources = {}
    originals = scan_originals()
    for entry in _read_jsonl(saved_index_path()):
        if entry.get("id") is None:
            continue
        key = str(entry["id"])
        run_id = entry.get("runId")
        image_file = entry.get("imageFile")
        original = None
        if run_id and image_file:
            original = f"{RUN_PREFIX}/{run_id}/{image_file}"
        if original is None:
            # Older index rows never recorded the file name; read it off disk.
            original = originals.get(str(entry.get("name")))
        sources[key] = {
            "id": entry.get("id"),
            "name": entry.get("name"),
            "runId": run_id,
            "savedAt": entry.get("savedAt"),
            "prompt": entry.get("prompt") or "",
            "url": entry.get("url") or "",
            "baseModel": entry.get("baseModel") or "",
            "declaredWidth": entry.get("width"),
            "declaredHeight": entry.get("height"),
            "original": original,
            "variants": [],
        }

    root = output_root()
    for pair in read_pairs():
        key = str(pair.get("id"))
        group = sources.get(key)
        if group is None:
            # Generated without a saved original: still worth showing, with the
            # original missing rather than the whole group disappearing.
            group = {
                "id": pair.get("id"),
                "name": pair.get("name"),
                "runId": None,
                "savedAt": None,
                "prompt": pair.get("prompt") or "",
                "url": "",
                "baseModel": "",
                "declaredWidth": None,
                "declaredHeight": None,
                "original": None,
                "variants": [],
            }
            sources[key] = group

        file = pair.get("file") or ""
        width = pair.get("width")
        height = pair.get("height")
        if file and (width is None or height is None):
            width, height, _ = image_info(root / file)
        group["variants"].append(
            {
                "variant": pair.get("variant") or "",
                "workflow": pair.get("workflow") or "",
                "file": file,
                "width": width,
                "height": height,
                "seed": pair.get("seed"),
                "at": pair.get("at") or "",
            }
        )

    groups = list(sources.values())
    for group in groups:
        group["variants"].sort(key=lambda v: (v.get("at") or "", v.get("variant") or ""))
        if group.get("original"):
            width, height, size_bytes = image_info(root / group["original"])
            group["originalWidth"] = width
            group["originalHeight"] = height
            group["originalBytes"] = size_bytes
        else:
            group["originalWidth"] = None
            group["originalHeight"] = None
            group["originalBytes"] = None

    # Groups with something to compare come first: the compare view exists to
    # show original against generated, and a group with only an original is
    # just a saved file.
    groups.sort(
        key=lambda g: (
            bool(g.get("variants")),
            g.get("savedAt") or "",
            str(g.get("id")),
        ),
        reverse=True,
    )
    save_size_cache()
    return groups


def merge_scanned(groups):
    """Add files found by name matching that no pairs record mentions.

    A batch run from an older version (or a workflow executed by hand) leaves
    no trace in pairs.jsonl. The file name still carries the stem, so the
    image still belongs in the group — it just has no model label.
    """
    scanned = scan_generated()
    if not scanned:
        return groups

    by_id = {str(group.get("id")): group for group in groups}
    for key, files in scanned.items():
        group = by_id.get(str(key))
        if group is None:
            continue
        known = {variant.get("file") for variant in group["variants"]}
        for item in files:
            if item["file"] in known:
                continue
            width, height, _ = image_info(output_root() / item["file"])
            group["variants"].append(
                {
                    "variant": "",
                    "workflow": "",
                    "file": item["file"],
                    "width": width,
                    "height": height,
                    "seed": None,
                    "at": "",
                }
            )
    save_size_cache()
    return groups


def _append_index(entry):
    path = saved_index_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(entry, ensure_ascii=False) + "\n")


async def save_items(items, options, run_id=None, token=None, proxy=None):
    """Download and/or write the selected items.

    ``options`` keys (all optional, default off):
      image    download the original picture
      workflow write the embedded workflow as ``.workflow.json``
      meta     write the full metadata as ``.meta.json``
      manifest append one line per item to ``<run>/manifest.jsonl``

    Returns ``{"run_id": ..., "dir": ..., "entries": [...], "errors": [...]}``.
    """
    run_id = run_id or new_run_id()
    wants = {
        "image": bool(options.get("image")),
        "workflow": bool(options.get("workflow")),
        "meta": bool(options.get("meta")),
        "manifest": bool(options.get("manifest", True)),
    }

    run_dir = output_root() / RUN_PREFIX / run_id
    run_dir.mkdir(parents=True, exist_ok=True)

    entries = []

    errors = []
    manifest_path = run_dir / "manifest.jsonl"

    async with civitai.new_session() as session:
        for record in items or []:
            parsed = parse_image(record)
            stem = parsed["name"]
            media_type = parsed.get("mediaType") or "image"
            entry = {
                "id": parsed["id"],
                "name": stem,
                "username": parsed["username"],
                "baseModel": parsed["baseModel"],
                "mediaType": media_type,
                "source_url": parsed["url"],
                "sourceUrl": source_page_url(parsed["id"]),
                "thumbnail": parsed.get("thumbnail"),
                "prompt": parsed["prompt"],
                "negative": parsed["negative"],
                "files": {},
            }

            try:
                if wants["image"] and parsed["url"]:
                    ext = civitai.extension_for(parsed["url"])
                    target = _unique(run_dir / f"{stem}.{ext}")
                    # A video is tens of megabytes, an image a few, so the
                    # ceiling cannot be the same for both.
                    limit = (
                        civitai.VIDEO_MAX_BYTES
                        if media_type == "video"
                        else civitai.IMAGE_MAX_BYTES
                    )
                    body = await civitai.download(
                        session, parsed["url"], proxy=proxy, max_bytes=limit
                    )
                    target.write_bytes(body)
                    entry["files"]["image"] = target.name

                if wants["workflow"] and parsed["workflow"]:
                    target = run_dir / f"{stem}.workflow.json"
                    _write_json(target, parsed["workflow"])
                    entry["files"]["workflow"] = target.name

                if wants["meta"]:
                    target = run_dir / f"{stem}.meta.json"
                    _write_json(
                        target,
                        {
                            "id": parsed["id"],
                            "url": parsed["url"],
                            "username": parsed["username"],
                            "baseModel": parsed["baseModel"],
                            "createdAt": parsed["createdAt"],
                            "width": parsed["width"],
                            "height": parsed["height"],
                            "stats": parsed["stats"],
                            "workflow_kind": parsed["workflow_kind"],
                            "meta": parsed["meta"],
                        },
                    )
                    entry["files"]["meta"] = target.name

            except civitai.CivitaiError as exc:
                errors.append({"id": parsed["id"], "error": str(exc)})
                entry["error"] = str(exc)

            if wants["manifest"]:
                with manifest_path.open("a", encoding="utf-8") as handle:
                    handle.write(json.dumps(entry, ensure_ascii=False) + "\n")

            # The global index is what the batch runner consults to avoid
            # re-processing an image whose original is already on disk, and
            # what the compare view uses to line up originals with the images
            # generated from them.
            _append_index({
                "id": parsed["id"],
                "name": parsed["name"],
                "runId": run_id,
                "dir": str(run_dir),
                "savedAt": time.strftime("%Y-%m-%dT%H:%M:%S"),
                "url": parsed["url"],
                "sourceUrl": source_page_url(parsed["id"]),
                "width": parsed["width"],
                "height": parsed["height"],
                "baseModel": parsed["baseModel"],
                "mediaType": media_type,
                "thumbnail": parsed.get("thumbnail"),
                "imageFile": entry["files"].get("image"),
                # The full prompt, not a preview: the compare view shows it.
                "prompt": parsed["prompt"],
            })

            entries.append(entry)


    return {
        "run_id": run_id,
        "dir": str(run_dir),
        "entries": entries,
        "errors": errors,
    }


def _write_json(path, payload):
    with path.open("w", encoding="utf-8") as handle:
        json.dump(payload, handle, ensure_ascii=False, indent=2)
