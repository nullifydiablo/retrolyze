# Linux demo renderer

For Windows, use the [FrameSift desktop app](WINDOWS.md). It processes raw demos with the installed Windows game.

The optional demo runner uses a separate, local [CounterStrike-Dataset checkout](https://github.com/AnirudhhRamesh/CounterStrike-Dataset/tree/01d8931200cd3c1758841b76d7eea6ff83f4602c) and a matching CS2 installation. It requests every playable camera in every available round of one unpacked CS2 `.dem`. It renders at 64 frames per second by default and enables multi-point ray checks. If you already have the RGB clips, camera data and poses, use [capture](CAPTURE.md) directly.

## Run a match

From `tools/framesift` on a prepared Linux x86-64 renderer host, run

```bash
python -m framesift.demo \
  --renderer /opt/CounterStrike-Dataset \
  --demo /data/match.dem \
  --work /data/match-work \
  --out /data/match-crops \
  --run
```

Omit `--run` to preview settings on any platform. The preview only parses paths and options. It creates no files and starts no processes. With `--run`, the runner checks the host, uses the checkout's `.venv/bin/python`, and starts the upstream local renderer. The runner never chooses a cloud executor, publishes a dataset, runs an installer, or requests a remote map.

- `--work` must be an empty directory, a new path or the same run's scratch folder. Allow space for the original recordings, pose tables and exported game assets. These can be much larger than the input demo.
- `--out` must be new or empty. If analysis is interrupted, keep `--work` and choose another output folder. The renderer reuses completed clips when the demo content, game build and settings match.
- `--fps 32` samples every second demo tick. At the default `--fps 64`, one frame covers one tick. The renderer checks the CSDM start and end ticks at 64 fps. Its additional tick probe only runs [at 32 fps on selected builds](https://github.com/AnirudhhRamesh/CounterStrike-Dataset/blob/01d8931200cd3c1758841b76d7eea6ff83f4602c/src/CounterStrike/renderer/container.py#L315-L319). Each frame uses the retained RGB frame ID to match its camera and pose data. That does not recover the original player's exact monitor frames.
- `--containers 1` is the default. Increase this only on a host with capacity for concurrent CS2 sessions. Changing the capture settings requires fresh scratch space.
- Depth capture defaults to on. It adds an occlusion check using the recorded depth buffer and disables multisample anti-aliasing in the renderer. The extra 16-bit `depth.mkv` videos require substantial disk space. At 1280×720 and 64 fps the uncompressed depth data is about 118 MB/s per POV before lossless compression. Use `--no-depth` to conserve space and rely on reconstructed geometry.
- `--no-rays` skips the extra joint-to-map checks. The image masks still use scene depth.

## Renderer prerequisites

Follow the [upstream local setup instructions](https://github.com/AnirudhhRamesh/CounterStrike-Dataset/blob/01d8931200cd3c1758841b76d7eea6ff83f4602c/scripts/README.md). Use a trusted checkout at the linked revision. The runner imports upstream Python code and invokes its local tools. Required components include

- Linux x86-64, NVIDIA drivers with Vulkan, NVENC and EGL, Xorg, xauth, xdpyinfo, GNU binutils (`readelf`), Docker Compose, NVIDIA Container Toolkit, the upstream AppArmor profile and its prebuilt `counterstrike-nvenc` image.
- Steam and a compatible installed CS2 build with the map to render. **The pinned upstream renderer supports only [three exact Linux client build IDs](https://github.com/AnirudhhRamesh/CounterStrike-Dataset/blob/01d8931200cd3c1758841b76d7eea6ff83f4602c/src/CounterStrike/renderer/capture/poses.cpp#L28-L32).** An updated client can fail with `POSES unsupported client build`. The client must also be able to play your demo. Set `STEAM_ROOT` when the Steam root differs from `~/.steam/debian-installation`. Run as the regular desktop user. The renderer itself uses noninteractive sudo for local Docker, display and mount operations.
- The upstream Python 3.12 virtual environment with the dataset, renderer and masks extras, including its patched demoparser2 wheel. FrameSift additionally requires Pillow in that environment. Keep the renderer's pinned Awpy release.
- The prepared annotation tool cache with Source2Viewer and the Awpy geometry converter, plus the .NET runtime and prebuilt `tools/annotations/bin/Release/net10.0/AssetExporter.dll`. The upstream setup helper prepares these tools separately from a capture.

The runner checks the installed client's ELF build ID against the renderer checkout before parsing the demo or starting CS2. Build your Docker image from that same checkout. Windows can preview the command and work with previously captured material. The demo adapter has automated tests using simulated renderer outputs. A complete game capture requires validation on a compatible NVIDIA host.

## Coverage and limits

FrameSift invokes the upstream [clip planner](https://github.com/AnirudhhRamesh/CounterStrike-Dataset/blob/01d8931200cd3c1758841b76d7eea6ff83f4602c/src/CounterStrike/dataset/preprocessing/extract.py#L57-L130) before the training dataset's quality filters. Short rounds, low movement or a missing teammate do not by themselves eliminate another player's clip. This is a replay analysis run. The exported scratch tables have not passed the upstream training release QA.

The planner looks for the latest playable attempt of each round with a recorded freeze end and result. It selects living players with a usable identity and team at the freeze end. It skips intervals starting before demo tick 352 and stops each camera at the safe round boundary or up to 1.5 seconds after death. FrameSift excludes the viewer's dead frames when extracting crops. Warmup, buy time, unsupported workshop maps, missing snapshots and malformed or split demos can leave gaps or cause an error. The adapter supports up to ten distinct player identities across a match.

Inspect `--work/coverage.json` for the round indices, recorded interval availability, planned POV indices, capture counts and completion status. An empty POV list means that round produced no usable clip plan. A completed run processed the planned clips, which may cover only part of the replay. If upstream parsing fails before planning, there is no coverage file for that attempt.

The intermediate clip folders are under `dataset/clips/map=…/match=…` in the scratch directory. The matching asset folder is `dataset/annotations/map=…/match=…/assets`. FrameSift renders the player meshes from the captured poses and uses map collision geometry from the local game build. Review the output against the source RGB in a few scenes with movement and partial cover. Collision geometry, reconstructed poses and approximate smoke checks can differ from the pixels a player saw.
