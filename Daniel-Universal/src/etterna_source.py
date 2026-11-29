"""Follow Etterna through a small Lua bridge that Daniel installs into the game.

Etterna has no API and its memory layout changes between builds, but its themes run Lua, so
Daniel adds an actor to the _fallback theme's system layer (on top of every screen, in every
theme). Once a second the actor compares the selected song, chart, rate and screen, and the
song position, with what it last wrote (in memory, no disk access). It writes
Save/daniel_bridge.txt only when one of them changes: a new map, chart, rate or screen, or the
song starting, pausing, resuming or jumping. Between writes Daniel moves the song time forward
itself from the last position, the file's write time and the rate.

The original layer file is kept next to it as "<name>.daniel-backup". Etterna loads theme
files when it starts, so the bridge works from the next start after it is installed.
"""

import glob
import os
import re
import sys
import time

IS_WINDOWS = sys.platform == "win32"

# The system layer is updated on every screen. (Bridge v1 lived in ScreenSyncOverlay, which
# Etterna only updates in gameplay, so the song select showed nothing.) Themes are told not to
# replace this file, so the _fallback copy is the one that runs.
LAYER_NAME = "ScreenSystemLayer error.lua"
LAYER = os.path.join("Themes", "_fallback", "BGAnimations", LAYER_NAME)
OLD_OVERLAY = os.path.join("Themes", "_fallback", "BGAnimations", "ScreenSyncOverlay overlay.lua")
BACKUP_SUFFIX = ".daniel-backup"
BRIDGE_FILE = "daniel_bridge.txt"
MARK_BEGIN = "-- DANIEL-BRIDGE BEGIN"
MARK_END = "-- DANIEL-BRIDGE END"
# v4: checks once a second, writes only on changes (v3 checked 10x a second, v2 wrote 20x)
BRIDGE_VERSION = "4"

BRIDGE_ACTOR = """    Def.ActorFrame {
        Name = "DanielBridge",
        InitCommand = function(self)
            -- what was last written, kept in memory so nothing is written twice
            local last_state, last_pos, moving = nil, nil, false
            local anchor_pos, anchor_clock, anchor_rate = 0, 0, 1
            local function get(f)
                local ok, v = pcall(f)
                if ok and v ~= nil then return tostring(v) end
                return ""
            end
            local function write(body)
                local f = RageFileUtil.CreateRageFile()
                if f:Open("Save/""" + BRIDGE_FILE + """", 2) then
                    f:Write(body .. "\\nend=1\\n")
                    f:Close()
                end
                f:destroy()
            end
            self:SetUpdateFunction(function()
                local song = GAMESTATE:GetCurrentSong()
                local steps = nil
                pcall(function() steps = GAMESTATE:GetCurrentSteps(PLAYER_1) end)
                local top = SCREENMAN:GetTopScreen()
                local rate = get(function() return GAMESTATE:GetSongOptionsObject("ModsLevel_Current"):MusicRate() end)
                if rate == "" then
                    rate = get(function() return GAMESTATE:GetSongOptionsObject("ModsLevel_Preferred"):MusicRate() end)
                end
                local state = table.concat({
                    "path=" .. (song and get(function() return song:GetSongFilePath() end) or ""),
                    "stepstype=" .. (steps and get(function() return steps:GetStepsType() end) or ""),
                    "difficulty=" .. (steps and get(function() return steps:GetDifficulty() end) or ""),
                    "description=" .. (steps and get(function() return steps:GetDescription() end) or ""),
                    "rate=" .. rate,
                    "screen=" .. (top and get(function() return top:GetName() end) or ""),
                }, "\\n")
                local now = GetTimeSinceStart()
                local pos = tonumber(get(function() return GAMESTATE:GetSongPosition():GetMusicSeconds() end)) or 0
                local now_moving = last_pos ~= nil and math.abs(pos - last_pos) > 0.0001
                last_pos = pos
                -- where the song should be if it kept going as last written; off by more than
                -- 0.1 s means a pause, restart or seek
                local expected = anchor_pos
                if moving then expected = anchor_pos + (now - anchor_clock) * anchor_rate end
                if state ~= last_state or now_moving ~= moving or math.abs(expected - pos) > 0.1 then
                    last_state, moving = state, now_moving
                    anchor_pos, anchor_clock, anchor_rate = pos, now, tonumber(rate) or 1
                    write(state .. "\\ntime=" .. pos .. "\\nmoving=" .. (moving and "1" or "0"))
                end
            end)
            self:SetUpdateFunctionInterval(1)
        end,
    },
"""


# --- Finding Etterna ---

def _etterna_process():
    """(exe path or "", start time as Unix seconds or None) of a running Etterna, or None."""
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
                if entry.szExeFile.lower() == "etterna.exe":
                    pid = entry.th32ProcessID
                    break
                ok = k32.Process32NextW(snap, ctypes.byref(entry))
        finally:
            k32.CloseHandle(snap)
        if pid is None:
            return None
        handle = k32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return "", None
        path, started = "", None
        try:
            buf = ctypes.create_unicode_buffer(1024)
            size = wintypes.DWORD(len(buf))
            if k32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
                path = buf.value
            # FILETIMEs: 100 ns steps since 1601
            created, ended, kern, user = (ctypes.c_ulonglong() for _ in range(4))
            if k32.GetProcessTimes(handle, ctypes.byref(created), ctypes.byref(ended),
                                   ctypes.byref(kern), ctypes.byref(user)):
                started = created.value / 1e7 - 11644473600.0
        finally:
            k32.CloseHandle(handle)
        return path, started

    for comm in glob.glob("/proc/[0-9]*/comm"):
        try:
            with open(comm) as fh:
                name = fh.read().strip()
        except OSError:
            continue
        if name.lower() in ("etterna", "etterna.exe"):
            proc = os.path.dirname(comm)
            try:
                started = os.stat(proc).st_ctime
            except OSError:
                started = None
            try:
                return os.readlink(os.path.join(proc, "exe")), started
            except OSError:
                return "", started
    return None


def _is_etterna_dir(path):
    return bool(path) and os.path.isdir(os.path.join(path, "Themes", "_fallback"))


def find_etterna_dir(exe_path=None):
    env = os.environ.get("ETTERNA_DIR")
    if _is_etterna_dir(env):
        return env
    if exe_path:
        d = os.path.dirname(exe_path)
        # Etterna.exe lives in <game>/Program/
        for cand in (os.path.dirname(d), d):
            if _is_etterna_dir(cand):
                return cand
    for cand in (r"C:\Games\Etterna", r"C:\Program Files\Etterna", r"C:\Program Files (x86)\Etterna"):
        if _is_etterna_dir(cand):
            return cand
    return None


def _read(path):
    with open(path, encoding="utf-8", errors="replace", newline="") as fh:
        return fh.read()


def _write(path, text):
    with open(path, "w", encoding="utf-8", newline="") as fh:
        fh.write(text)


def _remove_old_bridge(game_dir):
    """Take bridge v1 out of ScreenSyncOverlay. Returns True if the file changed."""
    path = os.path.join(game_dir, OLD_OVERLAY)
    try:
        text = _read(path)
    except OSError:
        return False
    if MARK_BEGIN not in text:
        return False
    text = re.sub(r"[ \t]*" + re.escape(MARK_BEGIN) + r".*?" + re.escape(MARK_END) + r"\r?\n?", "", text, flags=re.S)
    try:
        _write(path, text)
        if os.path.exists(path + BACKUP_SUFFIX):
            os.remove(path + BACKUP_SUFFIX)
    except OSError as e:
        print(f"[Etterna] Could not remove the old bridge from {path}: {e}")
        return False
    return True


def install_bridge(game_dir):
    """Add the bridge to the system layer. Returns "ok" (already there), "installed" or an error."""
    moved = _remove_old_bridge(game_dir)
    path = os.path.join(game_dir, LAYER)
    backup = path + BACKUP_SUFFIX
    try:
        text = _read(path)
    except OSError as e:
        return f"cannot read {path}: {e}"
    if MARK_BEGIN + " v" + BRIDGE_VERSION in text:
        return "installed" if moved else "ok"
    if MARK_BEGIN in text:
        # an older bridge: start again from the original file
        try:
            text = _read(backup)
        except OSError as e:
            return f"cannot read {backup}: {e}"
    # the file ends with "return <actor>": return a frame holding that actor and the bridge
    ms = list(re.finditer(r"(?m)^return\s+", text))
    if not ms:
        return "the system layer file has an unknown layout"
    m = ms[-1]
    original = text[m.end():].rstrip()
    new = (
        text[: m.start()]
        + "local daniel_original_layer = " + original + "\n"
        + MARK_BEGIN + " v" + BRIDGE_VERSION + " (added by Daniel; the original is in " + LAYER_NAME + BACKUP_SUFFIX + ")\n"
        + "return Def.ActorFrame {\n"
        + "    daniel_original_layer,\n"
        + BRIDGE_ACTOR
        + "}\n"
        + MARK_END + "\n"
    )
    try:
        if not os.path.exists(backup):
            _write(backup, text)
        _write(path, new)
    except OSError as e:
        return f"cannot write {path}: {e}"
    return "installed"


def _prefs_song_folders(save_dir):
    """AdditionalSongFolders from Save/Preferences.ini."""
    out = []
    try:
        with open(os.path.join(save_dir, "Preferences.ini"), encoding="utf-8", errors="replace") as fh:
            for line in fh:
                key, sep, v = line.partition("=")
                if sep and key.strip() == "AdditionalSongFolders":
                    out += [p.strip() for p in re.split(r"[,;]", v) if p.strip()]
    except OSError:
        pass
    return out


# --- Reader ---

class EtternaReader:
    """attach() once Etterna is running, then poll read()."""

    def __init__(self):
        self.game_dir = None
        self.save_dirs = []
        self.started = None           # when this Etterna started (Unix seconds)
        self.note = None              # shown under "waiting for a map" when there is something to do
        self._last_alive_check = 0.0
        self._last_time = 0.0
        self._cache = (None, 0.0, None)  # (path, mtime, parsed) of the last bridge file read

    def attach(self):
        proc = _etterna_process()
        if proc is None:
            return False
        exe, self.started = proc
        game_dir = find_etterna_dir(exe)
        if game_dir is None:
            print("[Etterna] Etterna is running but its folder was not found; set ETTERNA_DIR.")
            return False
        self.game_dir = game_dir
        appdata = os.environ.get("APPDATA")
        self.save_dirs = [os.path.join(game_dir, "Save")]
        if appdata:
            self.save_dirs.append(os.path.join(appdata, "Etterna", "Save"))
        status = install_bridge(game_dir)
        if status == "installed":
            print("[Etterna] Installed Daniel's bridge into the _fallback theme; restart Etterna once.")
            self.note = "Restart Etterna once to load Daniel's bridge"
        elif status != "ok":
            print(f"[Etterna] Could not install the bridge: {status}")
            self.note = "Could not install the bridge (see console)"
        else:
            self.note = None
        print(f"[Etterna] Attached. Folder: {game_dir}")
        return True

    def detach(self):
        self.game_dir = None

    def _bridge(self):
        """(fields, write time) of the newest bridge file written by this Etterna, or None."""
        best = None
        for d in self.save_dirs:
            p = os.path.join(d, BRIDGE_FILE)
            try:
                mt = os.path.getmtime(p)
            except OSError:
                continue
            if best is None or mt > best[0]:
                best = (mt, p)
        if best is None:
            return None
        mt, p = best
        # the bridge writes once when Etterna starts, so an older file is from an earlier run
        if self.started is not None and mt < self.started - 2.0:
            return None
        if self._cache[0] == p and self._cache[1] == mt:
            return self._cache[2], mt
        try:
            with open(p, encoding="utf-8", errors="replace") as fh:
                text = fh.read()
        except OSError:
            return None
        if "end=1" not in text:  # caught it half written
            return None
        d = {}
        for line in text.splitlines():
            k, sep, v = line.partition("=")
            if sep:
                d[k.strip()] = v.strip()
        self._cache = (p, mt, d)
        return d, mt

    def _real_path(self, vpath):
        """'/Songs/Pack/Song/x.sm' -> a file on disk."""
        v = vpath.replace("\\", "/").lstrip("/")
        if os.path.isabs(vpath) and os.path.exists(vpath):
            return vpath
        top, _, rest = v.partition("/")
        roots = []
        if top.lower() == "songs":
            roots = [os.path.join(self.game_dir, "Songs")]
            appdata = os.environ.get("APPDATA")
            if appdata:
                roots.append(os.path.join(appdata, "Etterna", "Songs"))
        elif top.lower() == "additionalsongs":
            for sd in self.save_dirs:
                roots += _prefs_song_folders(sd)
        else:
            roots = [self.game_dir]
            rest = v
        for r in roots:
            p = os.path.join(r, *rest.split("/"))
            if os.path.exists(p):
                return p
        return os.path.join(roots[0], *rest.split("/")) if roots else vpath

    def read(self):
        """The fields Daniel uses, shaped like tosu's v2 API, or None if Etterna has closed."""
        if self.game_dir is None:
            return None
        now = time.monotonic()
        if now - self._last_alive_check >= 1.0:
            self._last_alive_check = now
            if _etterna_process() is None:
                self.detach()
                return None

        got = self._bridge()
        if got is None or not got[0].get("path"):
            return {"folders": {"songs": "", "beatmap": None}, "files": {"beatmap": None}}
        b, written = got
        self.note = None

        try:
            rate = float(b.get("rate") or 1.0)
        except ValueError:
            rate = 1.0
        screen = b.get("screen", "")
        try:
            t = float(b.get("time") or 0.0) * 1000.0
        except ValueError:
            t = 0.0
        if "Gameplay" in screen:
            # the song kept going since the last write (the bridge writes again if it stops)
            if b.get("moving") == "1":
                t += max(0.0, time.time() - written) * rate * 1000.0
            self._last_time = t
        elif "Evaluation" in screen:
            t = self._last_time  # keep the graph full on the results screen
        else:
            t = 0.0

        folder, file = os.path.split(self._real_path(b["path"]))
        return {
            "folders": {"songs": "", "beatmap": folder},
            "files": {"beatmap": file},
            "chart": {
                "stepstype": b.get("stepstype"),
                "difficulty": b.get("difficulty"),
                "description": b.get("description"),
            },
            "beatmap": {"time": {"live": int(t)}},
            "play": {"mods": {"rate": rate}},
            "screen": screen,
            "realtime": False,
            "paused": False,
        }
