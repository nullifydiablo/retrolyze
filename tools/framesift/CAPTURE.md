# Extract crops from a rendered match

Use this command for a local [CounterStrike-Dataset](https://github.com/AnirudhhRamesh/CounterStrike-Dataset/tree/01d8931200cd3c1758841b76d7eea6ff83f4602c) recording with animated poses. For a raw CS2 demo, see [the demo runner](DEMOS.md). If you already have labelled images, use the simpler `images` command.

## Run

Use a trusted checkout of the linked revision with the dataset and masks extras installed. FrameSift imports the checkout's [mesh reader](https://github.com/AnirudhhRamesh/CounterStrike-Dataset/blob/01d8931200cd3c1758841b76d7eea6ff83f4602c/src/CounterStrike/dataset/annotations/masks/mask_models.py) and [pose iterator](https://github.com/AnirudhhRamesh/CounterStrike-Dataset/blob/01d8931200cd3c1758841b76d7eea6ff83f4602c/src/CounterStrike/dataset/annotations/masks/masks.py#L213-L241). The environment also needs Pillow and a working OpenGL 3.3 context with EGL on Linux. Start in `tools/framesift` and substitute your scratch directory, map and match ID.

```bash
renderer=/opt/CounterStrike-Dataset
source "$renderer/.venv/bin/activate"
export PYTHONPATH="$renderer/src/CounterStrike:${PYTHONPATH:-}"
base=/data/match-work/dataset
match=map=de_mirage/match=0123456789
assets="$base/annotations/$match/assets"
python -m framesift capture "$base/clips/$match" \
    --assets "$assets" --mesh "$assets/maps/de_mirage.mesh" \
    --out /data/match-crops --rays
```

Use an empty or new output directory. Omit `--rays` to skip the additional [joint visibility checks](RAYS.md). Use `--stride 4` for a quick pass over every fourth frame. The default stride of one processes each retained frame from every clip listed in `clips.parquet`.

The expected match layout is

```text
match=0123456789/
  clips.parquet
  events.parquet
  round=000/pov=00/
    metadata.json
    rgb.mp4
    poses.parquet
    cameras.parquet
    depth.mkv         optional
  round=000/pov=01/
    ...
```

Use exported assets from the recorded game build, including `models.json`, the corresponding glTF files under `assets/`, and an Awpy collision mesh for the map. FrameSift renders its own body and head masks. It does not require a precomputed `masks.mkv`. A matching `depth.mkv` in each POV folder enables an additional pixel occlusion check automatically. The demo runner requests this file by default unless you use `--no-depth`.

## What the annotations mean

- The unique frame key is `sequence` plus `frame_id`. Sequence includes the match, round and POV. Each decoded RGB frame is joined by index to both cameras and all poses with the same capture ID. Inconsistent counts and IDs stop the run. `tick` is the clip's `frame0_tick` plus its video frame index times `64 / fps`. This marks the replay sampling grid. It cannot establish the exact time a frame appeared on the original player's monitor.
- Team and player slots come from each round's roster. The default identifiers such as `pov02` are stable within the match when the recording is anonymised. Dead observers, teammates and enemies at or after their death ticks are excluded as targets. Original scenery, including other players, remains visible in the RGB screenshot.
- Each animated triangle is assigned to the head when its combined skin weight from a uniquely named head joint exceeds every other joint's weight. All of the model contributes to the body. The depth test includes walls, other players, held objects and the model itself. Foreground arms and equipment erase covered pixels. A recognised head with zero surviving pixels is `hidden`. An ambiguous or absent head binding is `unknown`. These labels describe visible mesh regions and can include attached headgear.
- With `events.parquet`, the adapter excludes recorded blind intervals and rejects individual targets whose eye-to-joint segments intersect a possible smoke cloud. The cloud approximation uses a 144-unit radius and centre 60 units above the event, as in the [dataset configuration](https://github.com/AnirudhhRamesh/CounterStrike-Dataset/blob/01d8931200cd3c1758841b76d7eea6ff83f4602c/configs/annotations/annotation_config.yaml). Missing expiry extends a cloud to the end of the round. `smoke_partial` means another target remained eligible. A missing events file generates a warning and disables both event checks.

Review several moving and partially covered examples against the RGB recording. Model weights, map collision geometry, transparent surfaces, shifting smoke, particles and frame alignment can all affect accuracy. A joint can be behind cover while a sleeve is still visible.

## Verify the adapter

With the same environment active, run

```bash
FRAMESIFT_GPU_TEST=1 python -m unittest discover -s tests -p test_capture.py -v
```

The fixture builds two small synthetic rounds with two cameras each. It checks animated head visibility behind a wall, first-person occlusion, side changes, frame alignment, transparency and crop export. It requires no game files.
