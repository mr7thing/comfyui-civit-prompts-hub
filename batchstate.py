"""Durable record of a running batch.

ComfyUI does not restore its queue after a restart, so a batch that was
running when the process died is simply gone — the prompts are lost and the
compute is wasted. This module keeps the batch on disk instead: the frozen
workflow, the options, and every entry that has not finished yet.

The file lives next to the produced images, under ``output/civitai/``, so it
survives a plugin reinstall and sits with the artefacts it describes.

There are two slots:

``batch_state.json``
    The batch this process is running. It is rewritten whenever the batch
    changes and removed once nothing is left to run.

``batch_interrupted.json``
    A batch that did not survive. It is filled when the plugin loads and a
    record with work still in it is found, and it is left alone afterwards:
    starting a new batch must not throw away the one that was interrupted.
"""

import json
import os
import time
from pathlib import Path

STATE_NAME = "batch_state.json"

# The frozen workflow graph is large (a few hundred KB) and changes only when
# a batch starts, so it is written to its own file and read back only when a
# resume actually needs it.
GRAPH_NAME = "batch_graph.json"

INTERRUPTED_STATE_NAME = "batch_interrupted.json"
INTERRUPTED_GRAPH_NAME = "batch_interrupted_graph.json"


def state_dir():
    """Where the state lives: next to the index and the pairs file."""
    from . import saver

    return saver.output_root() / saver.RUN_PREFIX


def state_path():
    return state_dir() / STATE_NAME


def graph_path():
    return state_dir() / GRAPH_NAME


def interrupted_state_path():
    return state_dir() / INTERRUPTED_STATE_NAME


def interrupted_graph_path():
    return state_dir() / INTERRUPTED_GRAPH_NAME


def _read_json(path):
    if not path.is_file():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return None


def _write_json(path, payload):
    """Write JSON so a crash mid-write cannot corrupt the file.

    The temporary file is flushed to disk before the rename, so what lands on
    disk is either the old state or the new one, never half of either.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + ".tmp")
    with temp.open("w", encoding="utf-8") as handle:
        json.dump(payload, handle, ensure_ascii=False)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(temp, path)


def _move(source, target):
    """Move a file over another one; a missing source is not an error."""
    if not source.is_file():
        return False
    target.parent.mkdir(parents=True, exist_ok=True)
    os.replace(source, target)
    return True


def save(state):
    """Persist the batch state (without the workflow graph)."""
    try:
        _write_json(state_path(), state)
        return True
    except OSError:
        return False


def save_graph(graph, meta=None):
    """Persist the frozen workflow separately; it is big and rarely changes."""
    payload = {"graph": graph, "meta": meta or {}, "savedAt": time.strftime("%Y-%m-%dT%H:%M:%S")}
    try:
        _write_json(graph_path(), payload)
        return True
    except OSError:
        return False


def load():
    """The saved batch state, or None when there is nothing to resume."""
    data = _read_json(state_path())
    if not isinstance(data, dict):
        return None
    return data


def load_graph():
    """The frozen workflow graph, or None."""
    data = _read_json(graph_path())
    if not isinstance(data, dict):
        return None
    return data


def clear():
    """Forget the running batch: both the state and the frozen graph."""
    for path in (state_path(), graph_path()):
        try:
            if path.is_file():
                path.unlink()
        except OSError:
            pass


def pending_entries(state):
    """Every entry that still has to run, waiting ones first."""
    if not state:
        return []
    entries = []
    entries.extend(state.get("pending") or [])
    entries.extend(state.get("inflight") or [])
    return entries


# --------------------------------------------------------------- the leftover


def adopt_interrupted():
    """Move a leftover batch out of the live slot.

    Called when the plugin loads. A record that still has work in it was
    written by a process that died, so it belongs to the interrupted slot —
    the slot a resume reads from — rather than to the batch this process is
    about to run.
    """
    state = load()
    if not state:
        return False
    if not pending_entries(state):
        # Nothing left to run: the record is just noise.
        clear()
        return False
    _move(state_path(), interrupted_state_path())
    _move(graph_path(), interrupted_graph_path())
    return True


def load_interrupted():
    """The interrupted batch, or None."""
    data = _read_json(interrupted_state_path())
    if not isinstance(data, dict):
        return None
    return data


def load_interrupted_graph():
    """The frozen workflow of the interrupted batch, or None."""
    data = _read_json(interrupted_graph_path())
    if not isinstance(data, dict):
        return None
    return data


def clear_interrupted():
    """Throw the interrupted batch away."""
    for path in (interrupted_state_path(), interrupted_graph_path()):
        try:
            if path.is_file():
                path.unlink()
        except OSError:
            pass


def promote_interrupted():
    """Take the interrupted batch back into the live slot.

    Only called once the caller has checked that both the record and its
    workflow are there: moving a record whose workflow is missing would
    destroy the only copy of what was left to run.
    """
    state = load_interrupted()
    if not state:
        return None
    _move(interrupted_state_path(), state_path())
    _move(interrupted_graph_path(), graph_path())
    return state
