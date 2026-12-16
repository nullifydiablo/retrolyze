# FrameSift for Windows

FrameSift reads local CS2 replay files. Each qualifying opponent gets a **128 × 128 screenshot with the real game background** and a matching transparent cutout on every recorded frame. There is no shot or damage trigger.

## Use the portable app

1. Keep `FrameSift.exe`, `_internal`, `HLAE` and any `maps` folder together on a writable local drive. Open **FrameSift.exe**. The portable build includes the Python runtime and FFmpeg.
2. Select a trusted, unpacked `.dem`. Use **Check plan** to count complete rounds, players, living camera views and estimated frames. This step reads the replay locally without starting CS2.
3. Close CS2 and keep Steam running. Use a compatible Windows x64 CS2 installation with the map installed. Steam Offline Mode is recommended. Choose a new output folder on a local SSD with room for temporary video.
4. Use **Quick test** for one view of up to 128 ticks. It favours a nearby opponent in the camera's field of view during the first three rounds. A completely obscured encounter can legitimately produce zero crops.
5. Review the images and `annotations.jsonl`. Choose **Full export** for all planned views. The app chooses a fresh folder for each run. **Open result** opens the last completed export.

**Only use the recording window for offline demo playback.** [HLAE](https://www.advancedfx.org/) launches a separate windowed CS2 process with `-insecure`. Never join a server from this process. The recording may show rapidly changing colours. Leave the game window open and avoid changing the camera, seeking or resizing while it records. The recorder requests a game exit after the last view. If a launch fails and the game stays open, close that window before retrying.

## Reading the result

- Open the top-level `annotations.jsonl` for one JSON object per screenshot and cutout pair. Resolve both paths relative to that file. Each folder under `clips` also has its own index. The top-level `summary.json` lists counts of pairs, skipped frames and tick ranges.
- The `image` field points to an RGB screenshot in `images`. The `cutout` field points to the aligned transparent PNG in `cutouts`. Both files share the same body and head coordinates. The screenshot retains all objects and people in the original scene. Each row describes its selected opponent.
- Each screenshot uses a fresh random horizontal and vertical crop position. All integer positions that keep the visible player and the window inside the source frame are equally likely. An edge or an exact fit may limit movement along one axis. `window_xywh` records the chosen window. Repeating an export can give different positions.
- `sequence` identifies the round and view. `pov` and `player` are stable pseudonyms within a match. Each opponent needs **at least 10 visible source pixels**. Disconnected limbs count together. Subjects larger than 128 pixels are reduced to fit with the surrounding scenery.
- `body` covers the complete visible silhouette including the head. `head` covers visible head-related materials intersected with that silhouette. Both include the original pixel count and `source` and `crop` measurements. In each, `xywh` means left, top, width, height in pixels. `center` uses the same top-left origin. An unavailable head region yields `unknown` and null measurements. The [coordinate guide](README.md#coordinates) explains padding and scale.
- `tick` is the fractional replay time in ticks at the captured camera view. `demo_tick` is its integer replay clock reading and `tick_fraction` is the remainder. Divide the fraction by 64 for seconds past that tick. `server_tick` uses the sampled round offset when available. `frame_id` is zero-based within the recording, including pre-roll. A replay cannot establish exactly what a player's original monitor presented.
- `visibility` is `rendered_matte`. The game keeps scene depth in the player layers. The separate `depth_checked` flag refers to the optional Linux depth-video comparison and stays false on Windows.
- With **additional map rays** enabled, `camera_xyz` and `rays.points_xyz` identify the segment endpoints. `rays.groups` gives static-map clearance per sample. Available points depend on the model and can include the eyes, origin and hand attachments. These points can be covered even if another part of the player is visible. The pixel mask decides which crops to save.

## Coverage and limits

The planner uses [demoparser2](https://github.com/LaihoE/demoparser) and complete playable rounds in standard 64 Hz CS2 demos. It follows living human players from freeze end to death, disconnect or round transition. It excludes warmup, incomplete rounds, spectator-only views and players without stable Steam IDs. It can miss substitutes who join a round after freeze time.

The recorder requests 1280 × 720 at 64 fps. The local processor checks frame counts, timestamps, dimensions, camera identity and opponent handles before labelling. The colour pass precedes the HUD. Per-player alpha, head materials, viewmodel and contrasting particle backgrounds are captured separately. Pixels with ambiguous player ownership are removed. Alpha and particle transmission use a half-coverage cutoff. Flash intervals and conservative smoke volumes can suppress visible fragments. Model skins, translucent surfaces and motion effects can affect boundaries. A box is exact for its decoded mask. Anatomical boundaries and the live player's perception remain estimates.

A full match can take hours. Every POV is rendered separately. Each temporary recording can occupy several GB. The default run frees the lossless video after each view. **Cancel** stops further work. Completed clip directories remain available. Use a new directory on the next run.

The app talks to its recorder on a one-use loopback WebSocket. It does not upload recordings. Map rays use a matching [Awpy geometry archive](https://github.com/pnxenopoulos/awpy-data/releases/tag/2000952). With rays enabled, a missing archive can be downloaded and verified against its pinned SHA-256. The bundled cache is used when present, otherwise the default is `%LOCALAPPDATA%\FrameSift\maps`. Downloads are pinned to CS2 ClientVersion 2000952. For a different build, supply a matching local `.mesh` via the CLI or turn off additional rays.

## Build from source

From the repository root in PowerShell, use a 64-bit Python 3.11 installation with Tk. Download the official [HLAE 2.193.2 zip](https://github.com/advancedfx/advancedfx/releases/tag/v2.193.2) and keep it outside the game directory.

```powershell
Set-Location tools\framesift
py -3.11 -m venv .venv
.\.venv\Scripts\python.exe -m pip install ".[windows,desktop]"
.\build-windows.ps1 -Python .\.venv\Scripts\python.exe -HlaeZip "$HOME\Downloads\hlae_2_193_2.zip" -Destination .\dist
.\dist\FrameSift\FrameSift.exe
```

The script checks the HLAE zip hash, builds the desktop executable and places the unchanged HLAE distribution and [FFmpeg from imageio-ffmpeg](https://github.com/imageio/imageio-ffmpeg) next to it. Keep all notices with the build. The renderer checks the executable, Source 2 component and FFmpeg hashes before launching. Use the official Windows x64 wheels with no external FFmpeg override.

## Command line

Run in `tools\framesift` after the above setup. Replace the sample paths with local paths.

```powershell
$python = ".\.venv\Scripts\python.exe"
$hlae = ".\dist\FrameSift\HLAE\HLAE.exe"
& $python -m framesift.windows --demo "D:\Demos\match.dem" --mode plan
& $python -m framesift.windows --demo "D:\Demos\match.dem" --mode test --out "D:\Samples\test" --hlae $hlae --rays
& $python -m framesift.windows --demo "D:\Demos\match.dem" --mode full --out "D:\Samples\match" --hlae $hlae --rays
```

The portable executable accepts the same arguments and finds its sibling HLAE installation. Use `--report path.json` with a fresh file name to capture results when running without a console. Add `--mesh D:\maps\de_mirage.mesh` to supply local geometry. The optional `--keep` flag retains the lossless videos and session metadata including Steam IDs and local paths, and enables game console logging. Keep that data private. Use `--recording D:\Samples\test\recording` with the original demo path, matching mode and a new output folder to decode an existing take without opening CS2.

## Tests

```powershell
& $python -m unittest discover -s tests -v
$env:FRAMESIFT_TEST_FFMPEG = (Resolve-Path .\dist\FrameSift\HLAE\ffmpeg\bin\ffmpeg.exe).Path
node --test tests\record.test.cjs
```

These tests exercise the planner, recorder state transitions, video alignment, map checks, crops and desktop worker without launching CS2. A real **Quick test** is the compatibility check for a specific game build, skin and replay.
