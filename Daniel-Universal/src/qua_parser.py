"""Read the notes of a Quaver .qua map (YAML) without needing PyYAML.

Only the parts Daniel uses are read: Mode, HasScratchKey and the HitObjects list
(StartTime, Lane, EndTime, Type). Lanes in .qua are 1-based; columns returned here are 0-based.
"""

MODE_KEYS = {
    "Keys1": 1, "Keys2": 2, "Keys3": 3, "Keys4": 4, "Keys5": 5,
    "Keys6": 6, "Keys7": 7, "Keys8": 8, "Keys9": 9, "Keys10": 10,
}

_NOTE_FIELDS = ("StartTime", "Lane", "EndTime", "Type")


def _strip_value(v):
    v = v.strip()
    if len(v) >= 2 and v[0] == v[-1] and v[0] in "'\"":
        v = v[1:-1]
    return v


def _to_int(v, default=0):
    try:
        return int(float(v))
    except (TypeError, ValueError):
        return default


class QuaMap:
    def __init__(self):
        self.mode = None
        self.has_scratch = False
        self.notes = []  # (column, start, end); end is -1 for a tap


def parse(file_path):
    qua = QuaMap()
    with open(file_path, "r", encoding="utf-8-sig", errors="replace") as f:
        lines = f.read().splitlines()

    in_hit_objects = False
    item_indent = None   # column of the "-" that starts each hit object
    current = None

    def flush():
        if current is None:
            return
        if str(current.get("Type", "Normal")).strip() in ("Mine", "1"):
            return  # mines are not notes you hit
        lane = _to_int(current.get("Lane"), 0)
        if lane < 1:
            return
        start = _to_int(current.get("StartTime"), 0)
        end = _to_int(current.get("EndTime"), 0)
        qua.notes.append((lane - 1, start, end if end > start else -1))

    for raw in lines:
        if not raw.strip() or raw.lstrip().startswith("#"):
            continue
        indent = len(raw) - len(raw.lstrip(" "))
        text = raw.strip()

        # a top-level key ends any section we are in
        if indent == 0 and not text.startswith("-"):
            if in_hit_objects:
                flush()
                current = None
                in_hit_objects = False
            key, _, value = text.partition(":")
            key = key.strip()
            value = _strip_value(value)
            if key == "Mode":
                qua.mode = value
            elif key == "HasScratchKey":
                qua.has_scratch = value.lower() == "true"
            elif key == "HitObjects":
                in_hit_objects = value != "[]"
                item_indent = None
            continue

        if not in_hit_objects:
            continue

        if text.startswith("- ") or text == "-":
            if item_indent is None:
                item_indent = indent
            if indent == item_indent:
                flush()
                current = {}
                text = text[1:].strip()
                indent = item_indent + 2
                if not text:
                    continue
            # deeper dashes belong to nested lists such as KeySounds

        if current is None or indent != item_indent + 2:
            continue
        key, _, value = text.partition(":")
        key = key.strip()
        if key in _NOTE_FIELDS:
            current[key] = _strip_value(value)

    if in_hit_objects:
        flush()

    qua.notes.sort(key=lambda n: (n[1], n[0]))
    return qua


def key_count(qua):
    k = MODE_KEYS.get(qua.mode or "", -1)
    if k > 0 and qua.has_scratch:
        k += 1
    return k
