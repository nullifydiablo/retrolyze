# FrameSift

FrameSift extracts **one transparent 128 × 128 PNG per visible enemy per recorded frame** from offline CS2 demos. It processes every available player view across playable rounds, without waiting for a shot or a damage event.

An enemy qualifies at **10 visible source pixels**. An arm and a leg on opposite sides of cover belong to the same crop. The space between them stays transparent. Two enemies in the same frame produce two images.

## Start here

| Your input | Command | What you need |
| --- | --- | --- |
| [Raw CS2 demo](tools/framesift/DEMOS.md) | `python -m framesift.demo` | A supported Linux CS2 build, NVIDIA, Docker and the local CounterStrike-Dataset renderer |
| [Recorded match](tools/framesift/CAPTURE.md) | `python -m framesift capture` | RGB clips, poses, cameras, matching model assets and map mesh |
| [Labelled images](tools/framesift/README.md) | `python -m framesift images` | RGB frames and aligned player ID masks on Windows or Linux |
| [3D points only](tools/framesift/RAYS.md) | `python -m framesift.raycast` | Recorded camera positions and either a map mesh or test triangles |

From a prepared renderer host, run

```bash
cd tools/framesift
python -m framesift.demo --renderer /opt/CounterStrike-Dataset \
  --demo /data/match.dem --work /data/match-work --out /data/crops --run
```

The [setup guide](tools/framesift/DEMOS.md) lists the required game builds and dependencies. Omit `--run` for a preview. The raw demo path uses a separate Linux capture pipeline. The original Windows HUD remains available in [the upstream guide](README.upstream.md).

## Measurements

`annotations.jsonl` gives the POV, enemy, frame ID, replay tick and visible body and head boxes in both source and crop pixels. Hidden heads have no box. Large subjects are scaled down to fit. The original pixel areas and dimensions remain available. See [output conventions](tools/framesift/README.md#coordinates).

FrameSift reconstructs a depth-tested player mask from the recorded camera and animated meshes. By default the demo runner also compares each pixel to captured scene depth and records multipoint raycasts against the map. A joint behind a corner can still have a visible sleeve, so **visible pixels decide whether a crop is saved**. Head labels use model weights. Smoke and flash handling are approximations.

## Verification

The test suite includes a synthetic two-round recording, real OpenGL rendering, animated occlusion, recorded depth, point visibility and exact crop measurements. Full demo replay needs a compatible host. See [how to run the tests](tools/framesift/README.md#tests).

## Credits

FrameSift is a fork of [cs-demo-ui](https://github.com/kauffinger/cs-demo-ui) by Konstantin Auffinger. [MIT licence](LICENSE) · [Third-party notices](THIRD-PARTY-NOTICES.md). The offline tools in [tools/framesift](tools/framesift) use [Awpy](https://awpy.readthedocs.io/en/latest/visibility.html) and a separate checkout of [CounterStrike-Dataset](https://github.com/AnirudhhRamesh/CounterStrike-Dataset). Game assets, recordings and external renderer code are not bundled.
