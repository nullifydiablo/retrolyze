# retrolyze for Windows

Open **retrolyze.exe** in its portable folder. Keep the support folders and scripts beside it. The app runs on Windows x64. It includes a C++17 desktop UI, demo planner, recorder controller, image exporter, geometry checks and annotation writer. No Python installation is needed.

## Export a match

1. Select an unpacked CS2 `.dem` from a trusted source. Click **Check plan** to see the number of rounds, camera views and estimated frames without starting the game.
2. For recording, close CS2 and keep Steam running. Use a compatible installed game and replay. Steam Offline Mode is recommended.
3. Leave **RGB threads** on **Auto** to use half of the logical CPU count, up to eight. Lower the setting if the computer becomes unresponsive. Map rays use offline geometry matched to the installed CS2 ClientVersion. Disable them if the map or version is unavailable.
4. Use **Quick test** to record up to 128 ticks from a single camera near a likely encounter. Review the results. **Full export** records all planned cameras for all complete rounds. A full match can take hours.
5. Click **Open result**. Each run gets a new folder. The top-level `summary.json` appears only after successful completion.

**The game window is for offline replay only.** retrolyze launches HLAE in a separate windowed CS2 session with `-insecure`. Never join a server in that session. The scene can flash rapidly. Leave the window open and avoid resizing, camera changes and seeking during capture. If startup fails and the game stays open, close it before retrying.

Each view is rendered at a requested 1280 × 720 and 64 frames per second. In full mode, one view can be exported while the next records. This uses up to two temporary takes. On low disk space the app processes one take at a time. Allow several GB per view on a local SSD. **Cancel** stops further work. Completed clips remain usable, while folders with a `.partial` suffix are unfinished. Start any retry in a fresh folder.

## Read the output

Open `annotations.jsonl`. Each line describes one opponent in one frame. File paths are relative to the index that contains them. Within `clips`, each camera also has a separate index.

- `image` points to a 128 × 128 RGB screenshot with the original game background. `cutout` points to the matching RGBA PNG with only that opponent visible. Other people can appear in the RGB image. Each row labels the selected opponent.
- Each player needs at least ten visible source pixels in total. Disconnected limbs stay together. A random crop is drawn independently along both axes from all integer windows that include the visible silhouette and fit inside the frame. Large subjects and background are reduced together. When a square exceeds a source dimension, the missing area is neutral grey in RGB and transparent in the cutout.
- `body` includes the head. `head` uses visible head-related materials intersected with the player mask. A missing head layer for an individual player gives `unknown` and null measurements. Both fields include the original pixel count, plus `source` and `crop` boxes with `xywh` and `center`. The origin is the top left. The X and Y axes increase rightwards and downwards. Coordinates are measured at pixel edges.
- `sequence`, `pov`, `player`, `frame_id`, `demo_tick` and `tick_fraction` identify the sample. Divide the fraction by 64 for seconds past the replay tick. A replay cannot recover an original monitor's presentation timestamp. `window_xywh` gives the chosen square in source pixels.
- `rays` records segment clearance against a static map mesh. Samples include the eyes, origin and available model attachment points. The per-pixel masks decide which crops qualify. A visible sleeve can extend beyond an occluded joint. `depth_checked` refers to a separate depth-video comparison in the legacy pipeline. Here the renderer uses scene depth when producing the player masks.

The planner follows living human players with stable Steam IDs after freeze time until death, disconnection or round transition. It skips warmup, partial rounds and spectator cameras. A late substitute can be missed. Flash intervals and conservative smoke estimates can exclude some visible pixels. Model materials, transparency and animation can affect head outlines. The exporter validates video dimensions, timestamps and frame counts and does not infer invisible anatomy.

If demo playback briefly repeats a timestamp, the first valid frame at that exact tick and fraction is kept. Later copies appear under `frame_flags.repeated_time` in the clip summary. All video layers still advance together. A backward jump to an unseen valid timestamp stops the export.

## Command line

The Windows executable accepts the following PowerShell examples. Use a new output directory and report filename each time. Quoted paths inside the argument string support spaces.

```powershell
Start-Process -Wait -FilePath .\retrolyze.exe -ArgumentList '--demo "D:\Demos\match.dem" --mode plan --report "D:\Demos\plan.json"'
Start-Process -Wait -FilePath .\retrolyze.exe -ArgumentList '--demo "D:\Demos\match.dem" --mode test --out "D:\Exports\preview" --threads 8 --rays'
Start-Process -Wait -FilePath .\retrolyze.exe -ArgumentList '--demo "D:\Demos\match.dem" --mode full --out "D:\Exports\match" --rays'
```

- `--threads 0` uses the automatic setting. The command line accepts 1 through 16 for manual RGB decoding. Each mask has its own single-thread decoder. Two workers save PNGs.
- `--mesh D:\maps\de_mirage.mesh` uses supplied matching geometry. `--cache` overrides the default `maps` folder, which uses the layout `<build>/geometry/<map>.mesh`.
- `--seed` with a positive integer makes the crop sequence reproducible for the same inputs and build. For a comparison against old exports, `--windows PATH` reads the crop positions from a previous JSONL index. Positions must remain valid for the recorded masks.
- `--keep` retains the raw videos and metadata and enables the CS2 console log. Retained folders contain Steam IDs and local paths. Keep them private.
- `--recording D:\Exports\preview\recording` decodes retained retrolyze or FrameSift recordings without starting CS2. Specify the same demo, mode and a fresh output folder. Only the JSON plan in the saved script is read. The script is never executed.
- `--report PATH` writes a status or error report to a fresh JSON file. `--hlae PATH` selects another copy of the verified HLAE distribution.

## Build from source

Use Windows x64 with Clang 20 in MSVC-compatible mode, lld-link, CMake, Ninja, MSVC headers, Windows SDK and nlohmann/json 3.9.1. From the directory containing CMakeLists.txt, run the following in a configured x64 developer shell.

```powershell
cmake -S . -B build -G Ninja -DCMAKE_CXX_COMPILER=clang-cl -DCMAKE_LINKER=lld-link -DCMAKE_BUILD_TYPE=Release -DJSON_INCLUDE_DIR=C:/Libraries
cmake --build build --parallel
ctest --test-dir build --output-on-failure
```

Use `package.ps1` with local copies of the dependencies. It checks the binary hashes before assembling a new folder. It accepts the official HLAE 2.193.2 zip, FFmpeg 7.1 from the imageio-ffmpeg 0.6.0 Windows x64 wheel, Node 22.14.0 x64, the Windows x64 MSVC build of @laihoe/demoparser2 0.42.3, and optional Awpy geometry for ClientVersion 2000952. Provide the appropriate third-party notices with the package.

```powershell
npm install --ignore-scripts --no-audit --no-fund --prefix deps @laihoe/demoparser2@0.42.3
.\package.ps1 -Executable build\retrolyze.exe -Destination dist\retrolyze -HlaeZip deps\hlae_2_193_2.zip -FFmpeg deps\ffmpeg.exe -NodeExe (Get-Command node.exe).Source -ParserDir deps\node_modules\@laihoe\demoparser2-win32-x64-msvc -GeometryZip deps\geometry.zip
$env:RETROLYZE_TEST_FFMPEG = (Resolve-Path deps\ffmpeg.exe).Path
node --test tests\record.test.cjs
```

To test the geometry against a reference dataset, set `TEST_MESH` and `TEST_ANNOTATIONS` when configuring CMake. The recorder simulation checks the actual FFmpeg presets when the variable above is set.

## Credits

This project retains the [cs-demo-ui](https://github.com/kauffinger/cs-demo-ui) fork history and upstream MIT notice. The C++ program controls [HLAE](https://github.com/advancedfx/advancedfx/releases/tag/v2.193.2) with a JavaScript recording bridge and invokes the [native Rust demo parser](https://github.com/LaihoE/demoparser) through a small Node adapter. FFmpeg processes lossless video. [Awpy geometry](https://github.com/pnxenopoulos/awpy-data/releases/tag/2000952) provides optional collision meshes. Third-party components retain their own licences.
