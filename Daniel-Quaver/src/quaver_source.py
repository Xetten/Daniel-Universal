"""Follow Quaver: from its memory through quaver_reader, or else from the files it writes,
quaver.db (read-only) and Logs/runtime.log.

Without quaver_reader:
- the map is the most recently played one in quaver.db (Map.LastTimePlayed), or one the
  user opened by hand (O key in Daniel);
- the rate comes from the mods of the latest saved score, or from the [ and ] keys;
- the screen (Select, Gameplay, Results...) comes from the "Screen has been switched to type"
  lines in runtime.log, and the song time during gameplay is estimated from a clock that
  starts when the Gameplay screen opens (Quaver writes no song time anywhere).

read() returns the same dict shape Daniel used for tosu, so the rest of the app is unchanged.
"""

import glob
import json
import os
import re
import sqlite3
import subprocess
import sys
import threading
import time

IS_WINDOWS = sys.platform == "win32"

# Quaver's audio starts a little before 0 when gameplay opens. Tunable if the graph runs early/late.
LEAD_IN_MS = float(os.environ.get("QUAVER_LEAD_IN_MS", "3000"))
DB_POLL_S = 0.5

RE_SCREEN = re.compile(r"Screen has been switched to type: `(\w+)`")

# ModIdentifier speed bits (bit index -> rate), from Quaver's ModIdentifier enum.
SPEED_BITS = {
    1: 0.5, 2: 0.6, 3: 0.7, 4: 0.8, 5: 0.9, 6: 1.1, 7: 1.2, 8: 1.3, 9: 1.4, 10: 1.5,
    11: 1.6, 12: 1.7, 13: 1.8, 14: 1.9, 15: 2.0,
    24: 0.55, 25: 0.65, 26: 0.75, 27: 0.85, 28: 0.95,
    33: 1.05, 34: 1.15, 35: 1.25, 36: 1.35, 37: 1.45, 38: 1.55,
    39: 1.65, 40: 1.75, 41: 1.85, 42: 1.95,
}


def mods_rate(mods):
    try:
        mods = int(mods)
    except (TypeError, ValueError):
        return 1.0
    if mods < 0:
        return 1.0
    for bit in sorted(SPEED_BITS):
        if mods & (1 << bit):
            return SPEED_BITS[bit]
    return 1.0


# --- Finding Quaver ---

def _running_exe_path():
    """Full path of a running Quaver executable, or "" if running but unknown, or None."""
    if IS_WINDOWS:
        import ctypes
        from ctypes import wintypes

        k32 = ctypes.WinDLL("kernel32", use_last_error=True)

        class PROCESSENTRY32W(ctypes.Structure):
            _fields_ = [
                ("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD),
                ("th32ProcessID", wintypes.DWORD), ("th32DefaultHeapID", ctypes.c_size_t),
                ("th32ModuleID", wintypes.DWORD), ("cntThreads", wintypes.DWORD),
                ("th32ParentProcessID", wintypes.DWORD), ("pcPriClassBase", ctypes.c_long),
                ("dwFlags", wintypes.DWORD), ("szExeFile", ctypes.c_wchar * 260),
            ]

        k32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
        k32.OpenProcess.restype = wintypes.HANDLE
        snap = k32.CreateToolhelp32Snapshot(0x2, 0)
        if not snap or snap == wintypes.HANDLE(-1).value:
            return None
        pid = None
        try:
            entry = PROCESSENTRY32W()
            entry.dwSize = ctypes.sizeof(entry)
            ok = k32.Process32FirstW(snap, ctypes.byref(entry))
            while ok:
                if entry.szExeFile.lower() == "quaver.exe":
                    pid = entry.th32ProcessID
                    break
                ok = k32.Process32NextW(snap, ctypes.byref(entry))
        finally:
            k32.CloseHandle(snap)
        if pid is None:
            return None
        handle = k32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return ""
        try:
            buf = ctypes.create_unicode_buffer(1024)
            size = wintypes.DWORD(len(buf))
            if k32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
                return buf.value
        finally:
            k32.CloseHandle(handle)
        return ""

    # Linux / macOS: look through /proc.
    for comm in glob.glob("/proc/[0-9]*/comm"):
        try:
            with open(comm) as fh:
                name = fh.read().strip()
        except OSError:
            continue
        if name.lower() in ("quaver", "quaver.exe"):
            try:
                return os.readlink(os.path.join(os.path.dirname(comm), "exe"))
            except OSError:
                return ""
    return None


def _steam_roots():
    home = os.path.expanduser("~")
    if IS_WINDOWS:
        roots = [r"C:\Program Files (x86)\Steam", r"C:\Program Files\Steam"]
    else:
        roots = [
            os.path.join(home, ".steam", "steam"),
            os.path.join(home, ".local", "share", "Steam"),
            os.path.join(home, ".var", "app", "com.valvesoftware.Steam", ".local", "share", "Steam"),
            os.path.join(home, "snap", "steam", "common", ".local", "share", "Steam"),
        ]
    libraries = []
    for root in roots:
        if not os.path.isdir(root):
            continue
        libraries.append(root)
        vdf = os.path.join(root, "steamapps", "libraryfolders.vdf")
        try:
            with open(vdf, encoding="utf-8", errors="replace") as fh:
                for m in re.finditer(r'"path"\s+"([^"]+)"', fh.read()):
                    libraries.append(m.group(1).replace("\\\\", "\\"))
        except OSError:
            pass
    return libraries


def _is_quaver_dir(path):
    return bool(path) and os.path.isfile(os.path.join(path, "quaver.db"))


def find_quaver_dir(exe_path=None):
    env = os.environ.get("QUAVER_DIR")
    if _is_quaver_dir(env):
        return env
    if exe_path and _is_quaver_dir(os.path.dirname(exe_path)):
        return os.path.dirname(exe_path)
    for lib in _steam_roots():
        cand = os.path.join(lib, "steamapps", "common", "Quaver")
        if _is_quaver_dir(cand):
            return cand
    return None


def _songs_folder(game_dir):
    """SongDirectory from quaver.cfg, else <game>/Songs."""
    value = None
    try:
        with open(os.path.join(game_dir, "quaver.cfg"), encoding="utf-8", errors="replace") as fh:
            for line in fh:
                key, sep, v = line.partition("=")
                if sep and key.strip() == "SongDirectory" and v.strip():
                    value = v.strip()
                    break
    except OSError:
        pass
    if not value:
        return os.path.join(game_dir, "Songs")
    return value if os.path.isabs(value) else os.path.join(game_dir, value)


def _find_file_ci(folder, name):
    p = os.path.join(folder, name)
    if os.path.exists(p):
        return p
    try:
        for f in os.listdir(folder):
            if f.lower() == name.lower():
                return os.path.join(folder, f)
    except OSError:
        pass
    return p


# --- Reader ---

class QuaverReader:
    """attach() once Quaver is running, then poll read()."""

    def __init__(self):
        self.game_dir = None
        self.songs = None
        self.db_path = None
        self.log_path = None

        self.screen = None
        self._log_pos = 0
        self._log_head = b""
        self._gameplay_started = None
        self._results_time = None

        self._last_alive_check = 0.0
        self._last_db_poll = 0.0
        self._db_map = (None, None)     # (Directory, Path) from quaver.db
        self._db_map_md5 = None
        self._last_score_id = None
        self._score_rate = None

        # set from Daniel's keys / file picker
        self.manual_path = None
        self.manual_rate = None

        # quaver_reader (memory) takes over from the files whenever it is working
        self.memory = MemoryHelper()
        self._mem_map = None
        self._mem_last_time = 0.0

    # --- Process ---

    def attach(self):
        exe = _running_exe_path()
        if exe is None:
            return False
        game_dir = find_quaver_dir(exe)
        if game_dir is None:
            print("[Quaver] Quaver is running but its folder was not found; set QUAVER_DIR.")
            return False
        self.game_dir = game_dir
        self.songs = _songs_folder(game_dir)
        self.db_path = _find_file_ci(game_dir, "quaver.db")
        self.log_path = os.path.join(game_dir, "Logs", "runtime.log")
        self._log_pos = 0
        self._log_head = b""
        self.screen = None
        self._last_score_id = None
        self._read_log()          # catch up on the current screen
        self._gameplay_started = None  # but don't treat an old Gameplay line as a live play
        self._results_time = None
        self._poll_db(force=True)
        print(f"[Quaver] Attached. Folder: {game_dir}, songs: {self.songs}")
        return True

    def detach(self):
        self.game_dir = None

    # --- runtime.log ---

    def _read_log(self):
        try:
            size = os.path.getsize(self.log_path)
            with open(self.log_path, "rb") as fh:
                head = fh.read(64)
                # Quaver rewrites the log on each launch.
                n = min(len(head), len(self._log_head))
                if size < self._log_pos or head[:n] != self._log_head[:n]:
                    self._log_pos = 0
                self._log_head = head
                fh.seek(self._log_pos)
                data = fh.read()
        except OSError:
            return
        # only use complete lines
        cut = data.rfind(b"\n")
        if cut < 0:
            return
        self._log_pos += cut + 1
        for line in data[: cut + 1].decode("utf-8", errors="replace").splitlines():
            m = RE_SCREEN.search(line)
            if m:
                self._on_screen(m.group(1))

    def _on_screen(self, screen):
        now = time.monotonic()
        prev = self.screen
        self.screen = screen
        if screen == "Gameplay":
            self._gameplay_started = now
            self._results_time = None
            # the play just started, so the map in the db may have changed
            self._last_db_poll = 0.0
        elif prev == "Gameplay":
            self._results_time = self._song_time(now) if screen == "Results" else None
            self._gameplay_started = None
        if prev != screen:
            print(f"[Quaver] Screen: {screen}")

    # --- quaver.db ---

    def _poll_db(self, force=False):
        now = time.monotonic()
        if not force and now - self._last_db_poll < DB_POLL_S:
            return
        self._last_db_poll = now
        uri = "file:" + self.db_path.replace("\\", "/") + "?mode=ro"
        try:
            con = sqlite3.connect(uri, uri=True, timeout=0.5)
        except sqlite3.Error:
            return
        try:
            row = con.execute(
                "SELECT Directory, Path, Md5Checksum FROM Map "
                "ORDER BY COALESCE(LastTimePlayed, 0) DESC LIMIT 1"
            ).fetchone()
            if row and row[0] and row[1]:
                if (row[0], row[1]) != self._db_map:
                    # a new map was played: it takes over from one picked by hand
                    if self._db_map != (None, None):
                        self.manual_path = None
                    self._db_map = (row[0], row[1])
                    self._db_map_md5 = row[2]
            srow = con.execute("SELECT Id, MapMd5, Mods FROM Score ORDER BY Id DESC LIMIT 1").fetchone()
            if srow:
                if self._last_score_id is None:
                    self._last_score_id = srow[0]
                    if srow[1] == self._db_map_md5:
                        self._score_rate = mods_rate(srow[2])
                elif srow[0] != self._last_score_id:
                    self._last_score_id = srow[0]
                    self._score_rate = mods_rate(srow[2])
                    self.manual_rate = None  # a new score tells us the real rate
        except sqlite3.Error:
            pass
        finally:
            con.close()

    # --- Time ---

    def _song_time(self, now):
        if self._gameplay_started is None:
            return 0
        return int((now - self._gameplay_started) * 1000.0 * self.rate() - LEAD_IN_MS)

    def rate(self):
        m = self.memory.latest()
        if m is not None:
            return _mem_rate(m)
        if self.manual_rate is not None:
            return self.manual_rate
        return self._score_rate or 1.0

    def memory_live(self):
        return self.memory.latest() is not None

    # --- Snapshot ---

    def read(self):
        """The fields Daniel uses, shaped like tosu's v2 API, or None if Quaver has closed."""
        if self.game_dir is None:
            return None
        now = time.monotonic()
        # a process snapshot is not free, so check that Quaver is alive once a second
        if now - self._last_alive_check >= 1.0:
            self._last_alive_check = now
            if _running_exe_path() is None:
                self.detach()
                return None
        self.memory.ensure_running()

        m = self.memory.latest()
        if m is not None:
            return self._read_memory(m)

        self._read_log()
        self._poll_db()

        if self.manual_path:
            folder, file = os.path.split(self.manual_path)
            songs = ""
        else:
            folder, file = self._db_map
            songs = self.songs or ""

        now = time.monotonic()
        if self._gameplay_started is not None:
            t = self._song_time(now)
        elif self._results_time is not None:
            t = self._results_time
        else:
            t = 0
        return {
            "folders": {"songs": songs, "beatmap": folder},
            "files": {"beatmap": file},
            "beatmap": {"time": {"live": t}},
            "play": {"mods": {"rate": self.rate()}},
            "screen": self.screen,
            "realtime": False,
            "paused": False,
        }

    def _songs_for_game(self, m):
        """Folder the map's Directory is relative to: Quaver's songs, or osu!'s for osu! maps."""
        if m.get("game") == MAP_GAME_OSU:
            return m.get("osu_songs") or _osu_songs_from_cfg(self.game_dir) or ""
        return self.songs or ""

    def _read_memory(self, m):
        """Snapshot from quaver_reader: the hovered map, the real rate and the real song clock."""
        sel = (m.get("directory"), m.get("path"))
        if sel != self._mem_map:
            if self._mem_map is not None:
                self.manual_path = None  # a new map was selected in Quaver
            self._mem_map = sel

        chart = None
        if self.manual_path:
            folder, file = os.path.split(self.manual_path)
            songs = ""
        elif m.get("game") == MAP_GAME_ETTERNA:
            # Etterna maps: Path is the full path of the .sm, and the chart is picked by name
            folder, file = os.path.split(m.get("path") or "")
            songs = ""
            chart = {"difficulty": m.get("difficulty")}
        else:
            folder, file = sel
            songs = self._songs_for_game(m)

        screen = (m.get("screen") or "").rsplit(".", 1)[-1]
        if screen != self.screen:
            print(f"[Quaver] Screen: {screen} (memory)")
            self.screen = screen

        if m.get("gameplay"):
            t = float(m.get("time") or 0.0)
            self._mem_last_time = t
        elif "Result" in screen:
            t = self._mem_last_time  # keep the graph full on the results screen
        else:
            t = 0.0
        return {
            "folders": {"songs": songs, "beatmap": folder},
            "files": {"beatmap": file},
            "chart": chart,
            "beatmap": {"time": {"live": int(t)}},
            "play": {"mods": {"rate": _mem_rate(m)}},
            "screen": screen,
            "realtime": True,
            "paused": bool(m.get("gameplay") and m.get("paused")),
        }


MAP_GAME_QUAVER = 0
MAP_GAME_OSU = 1
MAP_GAME_ETTERNA = 2


def _osu_songs_from_cfg(game_dir):
    """Same rule as Quaver: <folder of OsuDbPath>/Songs, or BeatmapDirectory from osu!.<user>.cfg."""
    db_path = None
    try:
        with open(os.path.join(game_dir, "quaver.cfg"), encoding="utf-8", errors="replace") as fh:
            for line in fh:
                key, sep, v = line.partition("=")
                if sep and key.strip() == "OsuDbPath" and v.strip():
                    db_path = v.strip()
                    break
    except (OSError, TypeError):
        return None
    if not db_path:
        return None
    osu_dir = os.path.dirname(db_path)
    songs = os.path.join(osu_dir, "Songs")
    try:
        cfgs = [
            os.path.join(osu_dir, f) for f in os.listdir(osu_dir)
            if f.lower().startswith("osu!.") and f.lower().endswith(".cfg") and f.lower() != "osu!.cfg"
        ]
        if cfgs:
            with open(max(cfgs, key=os.path.getmtime), encoding="utf-8", errors="replace") as fh:
                for line in fh:
                    key, sep, v = line.partition("=")
                    if sep and key.strip() == "BeatmapDirectory" and v.strip():
                        d = v.strip()
                        songs = d if os.path.isabs(d) else os.path.join(osu_dir, d)
                        break
    except OSError:
        pass
    return songs


def _mem_rate(m):
    try:
        r = float(m.get("rate") or 1.0)
    except (TypeError, ValueError):
        return 1.0
    return round(r, 2) if 0.25 <= r <= 4.0 else 1.0


class MemoryHelper:
    """Runs quaver_reader (C#, ClrMD) and keeps its latest JSON line.

    If the helper is missing or can't read Quaver, latest() returns None and the
    file-based reader above is used instead.
    """

    MAX_AGE_S = 0.5
    RESTART_WAIT_S = 5.0

    def __init__(self):
        self.proc = None
        self._latest = None
        self._latest_at = 0.0
        self._lock = threading.Lock()
        self._next_start = 0.0
        self._warned_missing = False
        self._last_status = None

    @staticmethod
    def _path():
        env = os.environ.get("QUAVER_READER_PATH")
        if env:
            return env
        base = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
        return os.path.join(base, "quaver_reader.exe" if IS_WINDOWS else "quaver_reader")

    def ensure_running(self):
        if self.proc is not None and self.proc.poll() is None:
            return
        now = time.monotonic()
        if now < self._next_start:
            return
        self._next_start = now + self.RESTART_WAIT_S
        path = self._path()
        if not os.path.exists(path):
            if not self._warned_missing:
                print(f"[Quaver] {path} not found: using the file-based reader (no song-select map, estimated time).")
                self._warned_missing = True
            return
        kwargs = {
            "stdin": subprocess.PIPE,
            "stdout": subprocess.PIPE,
            "stderr": subprocess.PIPE,
            "text": True,
            "encoding": "utf-8",
            "errors": "replace",
            "bufsize": 1,
        }
        if IS_WINDOWS:
            kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
        try:
            self.proc = subprocess.Popen([path], **kwargs)
        except OSError as e:
            print(f"[Quaver] Could not start quaver_reader: {e}")
            self.proc = None
            return
        print("[Quaver] Started quaver_reader (memory reading).")
        threading.Thread(target=self._pump_stdout, args=(self.proc,), daemon=True).start()
        threading.Thread(target=self._pump_stderr, args=(self.proc,), daemon=True).start()

    def _pump_stdout(self, proc):
        for line in proc.stdout:
            try:
                d = json.loads(line)
            except ValueError:
                continue
            if d.get("ok"):
                with self._lock:
                    self._latest = d
                    self._latest_at = time.monotonic()
            else:
                msg = d.get("message")
                if msg != self._last_status:
                    self._last_status = msg
                    print(f"[quaver_reader] {d.get('status')}: {msg}")

    @staticmethod
    def _pump_stderr(proc):
        for line in proc.stderr:
            print(line.rstrip())

    def latest(self):
        with self._lock:
            if self._latest is None or time.monotonic() - self._latest_at > self.MAX_AGE_S:
                return None
            return self._latest
