// quaver_reader: follows Quaver's state by reading (never writing) its memory.
//
// Quaver is open source, so instead of byte patterns this looks fields up by name with ClrMD,
// Microsoft's .NET debugging library, once per attach. After that it only follows pointers with
// plain memory reads. Chains (names from Quaver develop / Wobble / Quaver.API):
//
//   map    MapManager.<Selected>k__BackingField (Bindable<Map>) -> _value (Map)
//            -> <Directory>k__BackingField, <Path>k__BackingField, <Md5Checksum>k__BackingField, <Mode>k__BackingField,
//               <DifficultyName>k__BackingField, <Game>k__BackingField (0 Quaver, 1 osu!, 2 Etterna)
//   osu!   MapManager.<OsuSongsFolder>k__BackingField: where osu! maps' Directory lives
//   rate   AudioEngine.<Track>k__BackingField (AudioTrack) -> _rate (float)
//   screen GameBase._game (QuaverGame) -> <CurrentScreen>k__BackingField
//   time   if the screen is a GameplayScreen: <Timing>k__BackingField -> <Time>k__BackingField (double ms)
//   pause  GameplayScreen.<IsPaused>k__BackingField
//
// Output: one JSON object per line on stdout, about every 16 ms. It exits when stdin closes,
// so it never outlives Daniel.

using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Globalization;
using System.IO;
using System.Linq;
using System.Runtime.InteropServices;
using System.Text;
using System.Threading;
using Microsoft.Diagnostics.Runtime;

static class Program
{
    const int PollMs = 16;

    static int Main(string[] args)
    {
        bool once = args.Contains("--once");
        var stdout = new StreamWriter(Console.OpenStandardOutput(), new UTF8Encoding(false)) { AutoFlush = true };

        if (!once)
        {
            // Daniel holds our stdin open; when it closes (Daniel exited), stop.
            new Thread(() =>
            {
                try { while (Console.In.Read() >= 0) { } } catch { }
                Environment.Exit(0);
            }) { IsBackground = true }.Start();
        }

        while (true)
        {
            try
            {
                Process proc = FindQuaver();
                if (proc == null)
                {
                    Emit(stdout, Json.Status("waiting", "Quaver is not running"));
                    if (once) return 1;
                    Thread.Sleep(1000);
                    continue;
                }

                using (var q = new QuaverMemory(proc))
                {
                    Console.Error.WriteLine($"[quaver_reader] attached to pid {proc.Id}");
                    while (!proc.HasExited)
                    {
                        string line = q.Snapshot();
                        if (line != null) Emit(stdout, line);
                        if (once) return 0;
                        Thread.Sleep(PollMs);
                    }
                }
            }
            catch (Exception e)
            {
                // usually Quaver is still starting (types not loaded yet); try again soon
                Emit(stdout, Json.Status("error", e.Message));
                if (once) return 1;
                Thread.Sleep(2000);
            }
        }
    }

    static void Emit(StreamWriter w, string line)
    {
        try { w.WriteLine(line); }
        catch (IOException) { Environment.Exit(0); } // stdout closed: Daniel is gone
    }

    static Process FindQuaver()
    {
        foreach (var p in Process.GetProcesses())
        {
            try
            {
                if (string.Equals(p.ProcessName, "Quaver", StringComparison.OrdinalIgnoreCase))
                    return p;
            }
            catch { }
        }
        return null;
    }
}

sealed class QuaverMemory : IDisposable
{
    const string GameplayScreenType = "Quaver.Shared.Screens.Gameplay.GameplayScreen";

    readonly DataTarget target;
    readonly ClrRuntime runtime;
    readonly IMemory mem;

    readonly ulong selectedSlot;
    readonly ulong osuSongsSlot;
    readonly ulong trackSlot;
    readonly ulong gameSlot;

    int failures;
    readonly Dictionary<ulong, ClrType> types = new Dictionary<ulong, ClrType>();
    readonly Dictionary<(ulong, string), int> offsets = new Dictionary<(ulong, string), int>();

    public QuaverMemory(Process proc)
    {
        target = DataTarget.AttachToProcess(proc.Id, suspend: false);
        try
        {
            if (target.ClrVersions.Length == 0)
                throw new Exception("no .NET runtime in Quaver yet");
            runtime = target.ClrVersions[0].CreateRuntime();

            selectedSlot = StaticSlot("Quaver.Shared.Database.Maps.MapManager", "<Selected>k__BackingField");
            // where Quaver finds osu! maps (osu!/Songs/, or BeatmapDirectory from osu!'s cfg); optional
            try { osuSongsSlot = StaticSlot("Quaver.Shared.Database.Maps.MapManager", "<OsuSongsFolder>k__BackingField"); }
            catch { osuSongsSlot = 0; }
            trackSlot = StaticSlot("Quaver.Shared.Audio.AudioEngine", "<Track>k__BackingField");
            gameSlot = StaticSlot("Wobble.GameBase", "_game");

            mem = RuntimeInformation.IsOSPlatform(OSPlatform.Windows)
                ? (IMemory)new WindowsMemory(proc.Id)
                : new ClrMdMemory(target.DataReader);
        }
        catch
        {
            // the caller retries every few seconds, so don't leak a debugger session each time
            Dispose();
            throw;
        }
    }

    public void Dispose()
    {
        (mem as IDisposable)?.Dispose();
        runtime?.Dispose();
        target?.Dispose();
    }

    // --- Lookups (ClrMD) ---

    ulong StaticSlot(string typeName, string fieldName)
    {
        foreach (ClrModule module in runtime.EnumerateModules())
        {
            ClrType type = module.GetTypeByName(typeName);
            if (type == null) continue;
            ClrStaticField field = type.GetStaticFieldByName(fieldName);
            if (field == null)
                throw new Exception($"{typeName}.{fieldName} not found (did Quaver change?)");
            foreach (ClrAppDomain domain in runtime.AppDomains)
            {
                ulong addr = field.GetAddress(domain);
                if (addr != 0) return addr;
            }
            throw new Exception($"{typeName} statics are not initialised yet");
        }
        throw new Exception($"type {typeName} not loaded yet");
    }

    ClrType TypeOf(ulong methodTable)
    {
        if (methodTable == 0) return null;
        if (types.TryGetValue(methodTable, out ClrType t)) return t;
        t = runtime.GetTypeByMethodTable(methodTable);
        if (t == null)
        {
            runtime.FlushCachedData();
            t = runtime.GetTypeByMethodTable(methodTable);
        }
        if (t != null) types[methodTable] = t;
        return t;
    }

    ClrType TypeOfObject(ulong obj) => obj == 0 ? null : TypeOf(mem.Ptr(obj));

    /// Offset of an instance field from the object's address (MethodTable pointer included), or -1.
    int Offset(ulong obj, string field)
    {
        ulong mt = mem.Ptr(obj);
        var key = (mt, field);
        if (offsets.TryGetValue(key, out int off)) return off;

        off = -1;
        for (ClrType t = TypeOf(mt); t != null; t = t.BaseType)
        {
            ClrInstanceField f = t.GetFieldByName(field);
            if (f != null) { off = f.Offset + IntPtr.Size; break; }
        }
        if (TypeOf(mt) != null) offsets[key] = off; // don't cache answers for garbage MTs
        return off;
    }

    static bool Is(ClrType t, string fullName)
    {
        for (; t != null; t = t.BaseType)
            if (t.Name == fullName) return true;
        return false;
    }

    // --- Reads ---

    ulong PtrField(ulong obj, string field)
    {
        if (obj == 0) return 0;
        int off = Offset(obj, field);
        return off < 0 ? 0 : mem.Ptr(obj + (ulong)off);
    }

    string StringField(ulong obj, string field) => StringAt(PtrField(obj, field));

    string StringAt(ulong s)
    {
        if (s == 0) return null;
        // .NET string (64-bit): MethodTable, int32 length at +8, UTF-16 chars from +12
        int len = mem.I32(s + 8);
        if (len < 0 || len > 4096) return null;
        byte[] buf = mem.Bytes(s + 12, len * 2);
        return buf == null ? null : Encoding.Unicode.GetString(buf);
    }

    // --- Snapshot ---

    public string Snapshot()
    {
        try
        {
            mem.Refresh();

            // selected map (also while just hovering in song select)
            string dir = null, path = null, md5 = null, diff = null;
            int mode = 0, game = 0;
            ulong bindable = mem.Ptr(selectedSlot);
            ulong map = PtrField(bindable, "_value");
            if (map != 0)
            {
                dir = StringField(map, "<Directory>k__BackingField");
                path = StringField(map, "<Path>k__BackingField");
                md5 = StringField(map, "<Md5Checksum>k__BackingField");
                // an Etterna .sm holds several charts; Quaver picks one by its difficulty name
                diff = StringField(map, "<DifficultyName>k__BackingField");
                int mo = Offset(map, "<Mode>k__BackingField");
                if (mo >= 0) mode = mem.I32(map + (ulong)mo);
                // MapGame: 0 Quaver, 1 osu!, 2 Etterna
                int go = Offset(map, "<Game>k__BackingField");
                if (go >= 0) game = mem.I32(map + (ulong)go);
            }
            string osuSongs = osuSongsSlot != 0 ? StringAt(mem.Ptr(osuSongsSlot)) : null;

            // rate: ModManager sets the selected speed mod on the audio track
            double rate = 1.0;
            ulong track = mem.Ptr(trackSlot);
            if (track != 0)
            {
                int ro = Offset(track, "_rate");
                if (ro >= 0)
                {
                    float r = mem.F32(track + (ulong)ro);
                    if (r >= 0.25f && r <= 4.0f) rate = Math.Round(r, 3);
                }
            }

            // current screen, and the song clock while playing
            string screen = null;
            bool gameplay = false, paused = false;
            double time = 0;
            ulong gameObj = mem.Ptr(gameSlot);
            ulong scr = PtrField(gameObj, "<CurrentScreen>k__BackingField");
            ClrType st = TypeOfObject(scr);
            if (st != null)
            {
                screen = st.Name;
                if (Is(st, GameplayScreenType))
                {
                    gameplay = true;
                    ulong timing = PtrField(scr, "<Timing>k__BackingField");
                    if (timing != 0)
                    {
                        int to = Offset(timing, "<Time>k__BackingField");
                        if (to >= 0) time = mem.F64(timing + (ulong)to);
                    }
                    int po = Offset(scr, "<IsPaused>k__BackingField");
                    if (po >= 0) paused = mem.U8(scr + (ulong)po) != 0;
                }
            }

            return Json.Snapshot(dir, path, md5, diff, mode, game, osuSongs, rate, screen, gameplay, time, paused);
        }
        catch (Exception e) when (!(e is OutOfMemoryException))
        {
            // usually an object moved under us (GC); the next poll reads the chain again from the
            // statics. Daniel treats a long silence as "memory reading unavailable".
            if (++failures % 120 == 1)
                Console.Error.WriteLine("[quaver_reader] snapshot failed: " + e.Message);
            return null;
        }
    }
}

// --- Memory access ---

sealed class MemoryReadException : Exception
{
    public MemoryReadException(ulong addr) : base($"read failed at 0x{addr:X}") { }
}

interface IMemory
{
    void Refresh();
    byte[] Bytes(ulong addr, int size);
}

static class MemoryExt
{
    static byte[] Need(IMemory m, ulong addr, int size)
    {
        byte[] b = m.Bytes(addr, size);
        if (b == null) throw new MemoryReadException(addr);
        return b;
    }

    public static ulong Ptr(this IMemory m, ulong addr) => BitConverter.ToUInt64(Need(m, addr, 8), 0);
    public static int I32(this IMemory m, ulong addr) => BitConverter.ToInt32(Need(m, addr, 4), 0);
    public static float F32(this IMemory m, ulong addr) => BitConverter.ToSingle(Need(m, addr, 4), 0);
    public static double F64(this IMemory m, ulong addr) => BitConverter.ToDouble(Need(m, addr, 8), 0);
    public static byte U8(this IMemory m, ulong addr) => Need(m, addr, 1)[0];
}

/// Direct ReadProcessMemory: always fresh, no caching.
sealed class WindowsMemory : IMemory, IDisposable
{
    const uint PROCESS_VM_READ = 0x0010;
    const uint PROCESS_QUERY_LIMITED_INFORMATION = 0x1000;

    [DllImport("kernel32.dll", SetLastError = true)]
    static extern IntPtr OpenProcess(uint access, bool inherit, int pid);

    [DllImport("kernel32.dll", SetLastError = true)]
    static extern bool ReadProcessMemory(IntPtr process, IntPtr address, byte[] buffer, IntPtr size, out IntPtr read);

    [DllImport("kernel32.dll")]
    static extern bool CloseHandle(IntPtr handle);

    IntPtr handle;

    public WindowsMemory(int pid)
    {
        handle = OpenProcess(PROCESS_VM_READ | PROCESS_QUERY_LIMITED_INFORMATION, false, pid);
        if (handle == IntPtr.Zero)
            throw new Exception("could not open Quaver for reading (error " + Marshal.GetLastWin32Error() + ")");
    }

    public void Refresh() { }

    public byte[] Bytes(ulong addr, int size)
    {
        if (addr == 0 || size < 0) return null;
        var buf = new byte[size];
        if (size == 0) return buf;
        if (!ReadProcessMemory(handle, (IntPtr)(long)addr, buf, (IntPtr)size, out IntPtr got) || (long)got != size)
            return null;
        return buf;
    }

    public void Dispose()
    {
        if (handle != IntPtr.Zero) CloseHandle(handle);
        handle = IntPtr.Zero;
    }
}

/// Linux/macOS: ClrMD's own reader, flushed every poll so values are fresh.
sealed class ClrMdMemory : IMemory
{
    readonly IDataReader reader;
    public ClrMdMemory(IDataReader reader) { this.reader = reader; }

    public void Refresh() => reader.FlushCachedData();

    public byte[] Bytes(ulong addr, int size)
    {
        if (addr == 0 || size < 0) return null;
        var buf = new byte[size];
        return reader.Read(addr, buf) == size ? buf : null;
    }
}

// --- JSON (tiny, no dependencies) ---

static class Json
{
    static string Str(string s)
    {
        if (s == null) return "null";
        var sb = new StringBuilder("\"");
        foreach (char c in s)
        {
            switch (c)
            {
                case '"': sb.Append("\\\""); break;
                case '\\': sb.Append("\\\\"); break;
                case '\n': sb.Append("\\n"); break;
                case '\r': sb.Append("\\r"); break;
                case '\t': sb.Append("\\t"); break;
                default:
                    if (c < 0x20) sb.Append("\\u").Append(((int)c).ToString("x4"));
                    else sb.Append(c);
                    break;
            }
        }
        return sb.Append('"').ToString();
    }

    static string Num(double d) =>
        double.IsFinite(d) ? d.ToString("0.###", CultureInfo.InvariantCulture) : "0";

    static string Bool(bool b) => b ? "true" : "false";

    public static string Status(string status, string message) =>
        $"{{\"ok\":false,\"status\":{Str(status)},\"message\":{Str(message)}}}";

    public static string Snapshot(string dir, string path, string md5, string diff, int mode, int game,
                                  string osuSongs, double rate, string screen, bool gameplay, double time,
                                  bool paused) =>
        "{\"ok\":true" +
        ",\"directory\":" + Str(dir) +
        ",\"path\":" + Str(path) +
        ",\"md5\":" + Str(md5) +
        ",\"difficulty\":" + Str(diff) +
        ",\"mode\":" + mode.ToString(CultureInfo.InvariantCulture) +
        ",\"game\":" + game.ToString(CultureInfo.InvariantCulture) +
        ",\"osu_songs\":" + Str(osuSongs) +
        ",\"rate\":" + Num(rate) +
        ",\"screen\":" + Str(screen) +
        ",\"gameplay\":" + Bool(gameplay) +
        ",\"time\":" + Num(time) +
        ",\"paused\":" + Bool(paused) +
        "}";
}
