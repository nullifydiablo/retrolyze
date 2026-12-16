# FrameSift

FrameSift extracts **one transparent 128 × 128 PNG per visible enemy per recorded frame** from offline CS2 demos. It processes every available player view across playable rounds, without waiting for a shot or a damage event.

An enemy qualifies at **10 visible source pixels**. An arm and a leg on opposite sides of cover belong to the same crop. The space between them stays transparent. Two enemies in the same frame produce two images.

## Start here

**Windows** — Open `FrameSift.exe`, select an unpacked `.dem` and choose **Check plan**. With Steam running and CS2 closed, use **Quick test** for a two-second sample. **Full export** processes all planned player views. The app launches CS2 through HLAE for offline demo playback only. Never join a server in that window. See the [Windows guide and build instructions](tools/framesift/WINDOWS.md).

| Your input | Command | What you need |
| --- | --- | --- |
| [CS2 demo on Windows](tools/framesift/WINDOWS.md) | `FrameSift.exe` or `python -m framesift.windows` | Windows x64, Steam, compatible CS2, HLAE and FFmpeg |
| [CS2 demo on Linux](tools/framesift/DEMOS.md) | `python -m framesift.demo` | A supported Linux CS2 build, NVIDIA, Docker and the local CounterStrike-Dataset renderer |
| [Recorded match](tools/framesift/CAPTURE.md) | `python -m framesift capture` | RGB clips, poses, cameras, matching model assets and map mesh |
| [Labelled images](tools/framesift/README.md) | `python -m framesift images` | RGB frames and aligned player ID masks on Windows or Linux |
| [3D points only](tools/framesift/RAYS.md) | `python -m framesift.raycast` | Recorded camera positions and either a map mesh or test triangles |

To preview a match from a Windows source checkout with the Windows dependencies installed, run

```powershell
cd tools/framesift
python -m framesift.windows --demo "D:\Demos\match.dem" --mode plan
```

The original Windows HUD remains available in [the upstream guide](README.upstream.md).

## Measurements

`annotations.jsonl` gives the POV, enemy, frame ID, replay tick and visible body and head boxes in both source and crop pixels. Hidden heads have no box. Large subjects are scaled down to fit. The original pixel areas and dimensions remain available. See [output conventions](tools/framesift/README.md#coordinates).

Windows uses depth-tested per-player image layers rendered with the replay, with an extra material layer for heads. Linux uses animated meshes, model weights and optional recorded depth. Both can add map raycasts. A joint behind a corner can still have a visible sleeve, so **visible pixels decide whether a crop is saved**. Head segmentation and smoke and flash handling are approximate.

## Verification

The test suite includes a synthetic two-round recording, real OpenGL rendering, animated occlusion, recorded depth, point visibility and exact crop measurements. Full demo replay needs a compatible host. See [how to run the tests](tools/framesift/README.md#tests).

## Credits

FrameSift is a fork of [cs-demo-ui](https://github.com/kauffinger/cs-demo-ui) by Konstantin Auffinger. [MIT licence](LICENSE) · [Third-party notices](THIRD-PARTY-NOTICES.md). The offline tools use [Awpy](https://awpy.readthedocs.io/en/latest/visibility.html), [HLAE](https://www.advancedfx.org/) on Windows and a separate checkout of [CounterStrike-Dataset](https://github.com/AnirudhhRamesh/CounterStrike-Dataset) on Linux. This repository contains no game assets or recordings.
