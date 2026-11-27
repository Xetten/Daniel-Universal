# Daniel for Quaver

A fork of [Daniel](https://github.com/TheBagelOfMan/Daniel) by TheBagelOfMan (MIT): the real-time
4K rice difficulty calculator (XDC1, dans from 4th to Kappa), ported from osu!mania to
[Quaver](https://github.com/Quaver/Quaver).

## How it reads Quaver

Quaver has no tosu-style API, so Daniel has two readers and picks the best one that works.

### 1. Memory (automatic, default): `quaver_reader`

A small C# helper (`quaver_reader/`) attaches to `Quaver.exe` **read-only** with
[ClrMD](https://github.com/microsoft/clrmd), Microsoft's .NET debugging library. Quaver is open
source, so the helper finds fields **by name** instead of by byte patterns:

| What | Field in Quaver |
|---|---|
| Selected map (also while hovering in song select) | `MapManager.Selected` → `Map.Directory` / `Map.Path` |
| Rate | `AudioEngine.Track` → `_rate` (set from the selected speed mod) |
| Screen | `GameBase._game` → `QuaverGame.CurrentScreen` |
| Song time | `GameplayScreen.Timing` → `GameplayAudioTiming.Time` |
| Pause | `GameplayScreen.IsPaused` |

It never writes to Quaver or injects anything. It prints one JSON line about every 16 ms and
Daniel reads it. With it, everything is automatic: the map updates as you scroll, the rate follows
your mods, the graph follows the real song time and pauses show as red lines.

If Quaver renames those classes in an update, the helper prints which one it could not find, and
Daniel falls back to the file reader.

### 2. Files (fallback)

Used when `quaver_reader` is missing or can't read Quaver. Only `quaver.db` (opened read-only) and
`Logs/runtime.log` are read:

- the map is the most recently **played** map (not the hovered one), or a `.qua` opened with **O**;
- the rate is from your last score, or set by hand with **[** / **]**;
- the graph time is estimated from when the Gameplay screen opens (`QUAVER_LEAD_IN_MS`, default
  `3000`), and pauses are not seen.

### Finding Quaver

The folder comes from the running `Quaver.exe`, otherwise Steam libraries
(`steamapps/common/Quaver`), or the `QUAVER_DIR` environment variable. The songs folder is
`SongDirectory` in `quaver.cfg`, otherwise `<Quaver>/Songs`.

## A note on memory reading

`quaver_reader` only reads memory, like tosu does for osu!. Even so, ask the Quaver team (their
Discord) whether tools like this are fine before you use it on an online account. To use only the
file reader, delete `quaver_reader.exe` next to Daniel or set `QUAVER_READER_PATH` to a path that
does not exist.

## Controls

| Key | Action |
|---|---|
| Tab | cycle compact / statistics / graph |
| L | long notes on/off |
| [ or - / ] or + | rate -/+ 0.05x (file reader only, the memory reader follows Quaver) |
| R | rate back to automatic (file reader) |
| O | open a `.qua` file by hand (until you select another map) |

XDC1 is 4K only: 7K maps show "Invalid Beatmap".

## Building

Needs Python 3, the [Visual Studio 2022 Build Tools](https://visualstudio.microsoft.com/visual-cpp-build-tools/)
(C++ workload) and the [.NET 8 SDK](https://dotnet.microsoft.com/download/dotnet/8.0) for
`quaver_reader` (without the SDK the build still works, file reader only).

```bat
build_windows.bat
```

Output: `dist\Daniel-Quaver.exe`. On Linux use `./build_linux.sh` (`dist/Daniel-Quaver-linux`);
reading another process there needs ptrace permission (for example
`sudo sysctl kernel.yama.ptrace_scope=0`). `quaver_reader` is self-contained, so it makes the exe
bigger (around 70 MB), but no .NET install is needed to run it.

To check the helper on its own while Quaver is open:

```bat
dotnet run --project quaver_reader -- --once
```

## Credits

- TheBagelOfMan, for Daniel and XDC1
- LeoBlackMT, for the [VSRG Dan Estimation Benchmark](https://benchmark.leoblack.top)
- The Quaver team, for Quaver (MPL-2.0), the `.qua` format and `quaver.db`
- Microsoft, for ClrMD
- Vibecoded By Xetten :sunglasses:

## License

[MIT](LICENSE)
