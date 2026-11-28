"""Read the notes of a StepMania / Etterna chart (.sm or .ssc).

A file holds several charts; pick one with chart={"difficulty": ..., "description": ...,
"stepstype": ...} (any key may be missing). Times are in ms of song time, like Etterna's music
clock: beat 0 is at -OFFSET seconds.
"""

import bisect

# row characters: 1 tap, 2 hold head, 4 roll head, 3 hold/roll tail, L lift (played as a tap).
# M mines, F fakes and K keysounds are not hit, so they are left out.
TAP_CHARS = "1L"
HEAD_CHARS = "24"
TAIL_CHAR = "3"

STEPS_KEYS = {
    "dance-single": 4, "dance-solo": 6, "dance-double": 8, "dance-couple": 8, "dance-threepanel": 3,
    "pump-single": 5, "pump-halfdouble": 6, "pump-double": 10,
    "kb7-single": 7, "bm-single5": 6, "bm-single7": 8,
}


class SmChart:
    def __init__(self):
        self.stepstype = ""
        self.description = ""
        self.difficulty = ""
        self.meter = ""
        self.notedata = ""
        self.bpms = None      # per-chart timing in .ssc, else the song's
        self.stops = None
        self.delays = None
        self.offset = None


class SmMap:
    def __init__(self):
        self.keys = -1
        self.stepstype = ""
        self.notes = []        # (column, start, end); end is -1 for a tap


def _tags(text):
    """Yield (KEY, value) for each #KEY:value; in the file, in order."""
    i, n = 0, len(text)
    while True:
        i = text.find("#", i)
        if i < 0:
            return
        colon = text.find(":", i)
        if colon < 0:
            return
        key = text[i + 1:colon].strip().upper()
        end = text.find(";", colon)
        # a missing ';' runs to the next tag (some files forget it)
        nxt = text.find("\n#", colon)
        if end < 0 or (0 <= nxt < end):
            end = nxt if nxt >= 0 else n
        yield key, text[colon + 1:end]
        i = end + 1


def _pairs(value):
    """'0.000=120.000,4.000=150.000' -> [(0.0, 120.0), (4.0, 150.0)]"""
    out = []
    for part in value.split(","):
        a, sep, b = part.partition("=")
        if not sep:
            continue
        try:
            out.append((float(a.strip()), float(b.strip())))
        except ValueError:
            continue
    return out


def _float(value, default=0.0):
    try:
        return float(value.strip())
    except (ValueError, AttributeError):
        return default


def _read_text(path):
    with open(path, "rb") as fh:
        raw = fh.read()
    for enc in ("utf-8-sig", "cp1252", "latin-1"):
        try:
            text = raw.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    # drop // comments
    return "\n".join(line.split("//", 1)[0] for line in text.splitlines())


def read_charts(path):
    """Return (charts, song_bpms, song_stops, song_delays, song_offset)."""
    text = _read_text(path)
    charts = []
    bpms, stops, delays, offset = [], [], [], 0.0
    cur = None  # .ssc chart being read
    for key, value in _tags(text):
        if key == "NOTEDATA":
            cur = SmChart()
            charts.append(cur)
        elif key == "NOTES" or key == "NOTES2":
            if cur is not None and not cur.notedata:
                cur.notedata = value  # .ssc: the other fields came as their own tags
            else:
                f = value.split(":")
                if len(f) >= 6:
                    c = SmChart()
                    c.stepstype, c.description, c.difficulty, c.meter = (s.strip() for s in f[:4])
                    c.notedata = f[-1]
                    charts.append(c)
                cur = None
        elif key == "STEPSTYPE" and cur is not None:
            cur.stepstype = value.strip()
        elif key == "DESCRIPTION" and cur is not None:
            cur.description = value.strip()
        elif key == "DIFFICULTY" and cur is not None:
            cur.difficulty = value.strip()
        elif key == "METER" and cur is not None:
            cur.meter = value.strip()
        elif key == "BPMS":
            if cur is not None:
                cur.bpms = _pairs(value)
            else:
                bpms = _pairs(value)
        elif key in ("STOPS", "FREEZES"):
            if cur is not None:
                cur.stops = _pairs(value)
            else:
                stops = _pairs(value)
        elif key == "DELAYS":
            if cur is not None:
                cur.delays = _pairs(value)
            else:
                delays = _pairs(value)
        elif key == "OFFSET":
            if cur is not None:
                cur.offset = _float(value)
            else:
                offset = _float(value)
    return charts, bpms, stops, delays, offset


# old .sm difficulty names, as StepMania reads them
DIFFICULTY_ALIASES = {
    "basic": "easy", "light": "easy",
    "another": "medium", "standard": "medium", "trick": "medium", "somewhattricky": "medium",
    "heavy": "hard", "maniac": "hard", "ssr": "hard",
    "expert": "challenge", "oni": "challenge", "smaniac": "challenge",
}


def _norm(s):
    """'Difficulty_Hard' -> 'hard', 'StepsType_Dance_Single' -> 'dance-single'."""
    s = (s or "").strip().lower()
    for prefix in ("difficulty_", "stepstype_"):
        if s.startswith(prefix):
            s = s[len(prefix):]
    s = s.replace("_", "-")
    return DIFFICULTY_ALIASES.get(s, s)


def select_chart(charts, chart=None):
    chart = chart or {}
    want_type = _norm(chart.get("stepstype"))
    want_diff = _norm(chart.get("difficulty"))
    want_desc = (chart.get("description") or "").strip().lower()

    pool = [c for c in charts if c.notedata.strip()]
    if want_type:
        typed = [c for c in pool if _norm(c.stepstype) == want_type]
        pool = typed or pool
    else:
        singles = [c for c in pool if _norm(c.stepstype) == "dance-single"]
        pool = singles or pool
    if want_diff:
        same = [c for c in pool if _norm(c.difficulty) == want_diff]
        # Quaver names Etterna charts by the raw difficulty field, which may be a description
        if not same:
            same = [c for c in pool if c.description.strip().lower() == want_diff]
        if same:
            pool = same
    if want_desc and len(pool) > 1:
        same = [c for c in pool if c.description.strip().lower() == want_desc]
        pool = same or pool
    return pool[0] if pool else None


class _Timing:
    """Beat -> ms, with BPM changes, stops (after the row) and delays (before the row)."""

    def __init__(self, bpms, stops, delays, offset):
        bpms = sorted((b, v) for b, v in bpms if v > 0) or [(0.0, 120.0)]
        if bpms[0][0] > 0:
            bpms.insert(0, (0.0, bpms[0][1]))
        self.beats = [b for b, _ in bpms]
        self.bpms = [v for _, v in bpms]
        # ms at the start of each BPM segment, before stops
        self.starts = [0.0]
        for i in range(1, len(bpms)):
            self.starts.append(self.starts[-1] + (self.beats[i] - self.beats[i - 1]) * 60000.0 / self.bpms[i - 1])
        self.stops = sorted((b, s * 1000.0) for b, s in stops if s > 0)
        self.delays = sorted((b, s * 1000.0) for b, s in delays if s > 0)
        self.offset_ms = -offset * 1000.0

    def ms(self, beat):
        i = max(0, bisect.bisect_right(self.beats, beat) - 1)
        t = self.starts[i] + (beat - self.beats[i]) * 60000.0 / self.bpms[i]
        t += sum(ms for b, ms in self.stops if b < beat - 1e-6)
        t += sum(ms for b, ms in self.delays if b <= beat + 1e-6)
        return self.offset_ms + t


def parse(path, chart=None):
    charts, bpms, stops, delays, offset = read_charts(path)
    c = select_chart(charts, chart)
    m = SmMap()
    if c is None:
        return m
    timing = _Timing(
        c.bpms if c.bpms else bpms,
        c.stops if c.stops is not None else stops,
        c.delays if c.delays is not None else delays,
        c.offset if c.offset is not None else offset,
    )
    m.stepstype = _norm(c.stepstype)

    measures = c.notedata.split(",")
    open_heads = {}
    width = 0
    for mi, measure in enumerate(measures):
        rows = [r.strip() for r in measure.split("\n")]
        rows = [r for r in rows if r]
        if not rows:
            continue
        per_row = 4.0 / len(rows)
        for ri, row in enumerate(rows):
            width = max(width, len(row))
            beat = mi * 4.0 + ri * per_row
            t = None
            for col, ch in enumerate(row):
                if ch == "0":
                    continue
                if t is None:
                    t = int(round(timing.ms(beat)))
                if ch in TAP_CHARS:
                    m.notes.append([col, t, -1])
                elif ch in HEAD_CHARS:
                    note = [col, t, -1]
                    m.notes.append(note)
                    open_heads[col] = note
                elif ch == TAIL_CHAR:
                    note = open_heads.pop(col, None)
                    if note is not None and t > note[1]:
                        note[2] = t

    m.keys = STEPS_KEYS.get(m.stepstype, width or -1)
    m.notes = sorted((tuple(n) for n in m.notes), key=lambda n: (n[1], n[0]))
    return m


def key_count(m):
    return m.keys
