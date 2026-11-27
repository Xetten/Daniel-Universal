"""Read the notes of an osu!mania .osu file, for osu! maps that Quaver loads from osu!.db."""

LN_TYPE_FLAG = 128


class OsuMap:
    def __init__(self):
        self.mode = None       # osu! game mode: 3 is mania
        self.keys = -1         # CircleSize is the key count in mania
        self.notes = []        # (column, start, end); end is -1 for a tap


def parse(file_path):
    m = OsuMap()
    section = None
    with open(file_path, "r", encoding="utf-8-sig", errors="replace") as f:
        for raw in f:
            line = raw.strip()
            if not line or line.startswith("//"):
                continue
            if line.startswith("[") and line.endswith("]"):
                section = line[1:-1]
                continue

            if section in ("General", "Difficulty"):
                key, sep, value = line.partition(":")
                if not sep:
                    continue
                key, value = key.strip(), value.strip()
                if key == "Mode":
                    m.mode = int(float(value))
                elif key == "CircleSize":
                    m.keys = int(round(float(value)))
                continue

            if section == "HitObjects" and m.keys > 0:
                p = line.split(",")
                if len(p) < 5:
                    continue
                x = int(float(p[0]))
                start = int(float(p[2]))
                typ = int(p[3])
                col = min(max(x * m.keys // 512, 0), m.keys - 1)
                end = -1
                if typ & LN_TYPE_FLAG and len(p) > 5:
                    end = int(float(p[5].split(":")[0]))
                    if end <= start:
                        end = -1
                m.notes.append((col, start, end))

    m.notes.sort(key=lambda n: (n[1], n[0]))
    return m


def key_count(m):
    # Quaver only loads osu!mania maps; mode 3 is mania (missing Mode means standard)
    if m.mode != 3:
        return -1
    return m.keys
