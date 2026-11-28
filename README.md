# Daniel-Universal

**A real-time 4K rice dan calculator for Quaver, osu! and Etterna, in one program.**

Open Daniel-Universal, then open any of the three games. Daniel finds the game, follows the map
you select and shows its dan, skillsets and a difficulty graph that moves with the song.

**[Download Daniel-Universal.exe](https://github.com/Xetten/Daniel-Universal/releases/latest)**
(Windows 10/11, nothing to install)

| Game | What to do |
|---|---|
| **Quaver** | Nothing: it works on its own. Also reads osu! and Etterna maps loaded in Quaver. |
| **osu!** (stable) | Nothing: it works on its own. |
| **osu!lazer** | Run [tosu](https://tosu.app) too. |
| **Etterna** | The first time, Daniel adds a small script to Etterna; **restart Etterna once**. |

## Controls

| Key | Action |
|---|---|
| Tab | cycle compact / statistics / graph |
| L | long notes on/off |
| [ or - / ] or + | rate -/+ 0.05x (Quaver, only when the memory reader can't run) |
| R | rate back to automatic (Quaver) |
| O | open a `.qua`, `.osu`, `.sm` or `.ssc` by hand (Quaver) |

Dans run from 4th to Kappa, with Low, Mid and High tiers. Red lines on the graph are pauses.
Rates (DT, HT, custom rates, Etterna and Quaver rates) are followed automatically.
XDC1 is 4K only: other key counts show "Invalid Beatmap".

## How it follows each game

Daniel checks for the games in this order and uses the first one it finds: tosu, Quaver, osu!stable,
Etterna.

- **Quaver** has no API, so a small helper (`quaver_reader`) reads Quaver's memory **read-only**
  with Microsoft's ClrMD. Quaver is open source, so it finds fields by name: the selected map (also
  while you scroll), the rate, the screen, the song time and pause. If that fails, Daniel falls back
  to `quaver.db` and `Logs/runtime.log` (last played map, estimated time).
- **osu!stable** is read from memory (the approach from LeoBlackMT's osumania map analyser).
  **osu!lazer** and Linux go through tosu.
- **Etterna** runs theme Lua, so Daniel adds an actor to
  `Themes/_fallback/BGAnimations/ScreenSystemLayer error.lua` that writes the selected song, chart,
  rate and song time to `Save/daniel_bridge.txt`. The original file is kept as
  `ScreenSystemLayer error.lua.daniel-backup`; copy it back to remove the script.

Memory reading only reads, like tosu. Even so, check with each game's team whether tools like this
are fine before using them on an online account.

## How the difficulty is calculated

The algorithm is [XDC1](https://github.com/TheBagelOfMan/xdc1) by TheBagelOfMan, built from the
ground up for 4K. It computes an overall difficulty, a strain graph and 7 skillsets (Daniel shows
the most relevant ones) by modelling how each hand may tap (fingers, wrists, jitter), then adds
hold and stamina strain. The graph is the strain without stamina. The calculation runs when the map
is selected, so it has little effect on game performance.

On LeoBlackMT's [VSRG Dan Estimation Benchmark](https://benchmark.leoblack.top), on 1,115 4K rice
maps from Alpha to Theta (excluding marathon courses), XDC1 has a mean error of 0.174 dan: 68% of
maps within 0.2 of their dan, 95% within half a dan. Marathon courses are overrated (stamina), and
long notes are not fitted to the benchmark's LN scale on purpose.

## Building from source

Needs Python 3, the [Visual Studio 2022 Build Tools](https://visualstudio.microsoft.com/visual-cpp-build-tools/)
(C++ workload) and the [.NET 8 SDK](https://dotnet.microsoft.com/download/dotnet/8.0) for
`quaver_reader`.

```bat
build_windows.bat
```

Output: `dist\Daniel-Universal.exe`. Every push to `main` also builds it on GitHub Actions and
publishes it as a release.

## Credits

- TheBagelOfMan, for [Daniel](https://github.com/TheBagelOfMan/Daniel) and XDC1
- LeoBlackMT, for the benchmark and the osu! memory reading approach
- [tosu](https://tosu.app) (KotRik, Cherry)
- The Quaver team, for Quaver (MPL-2.0) and its formats; the Etterna team, for Etterna
- Microsoft, for ClrMD
- Vibecoded by Xetten 😎

## License

[MIT](LICENSE)
