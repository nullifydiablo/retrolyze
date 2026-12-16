# FrameSift export guide

Use the [Windows desktop app](WINDOWS.md) or [Linux demo runner](DEMOS.md) for a raw match, [capture](CAPTURE.md) for recorded match folders, or [raycasts](RAYS.md) for point-level geometry. All example commands start in `tools/framesift`.

## Existing images

On Windows or Linux with Python 3.11 or later, install the package and run the image importer.

```sh
python -m pip install .
python -m framesift images input/frames.jsonl --out crops
```

For each POV and frame, save the RGB screenshot, a lossless single-channel PNG of visible player IDs and optionally a head ID PNG. Put all three files below the manifest directory. Pixels outside a player have label 0. Use the same ID per player in both masks. These masks must already account for occlusion. An ordinary screenshot alone lacks the necessary player IDs.

Use one object per line in `input/frames.jsonl`. Here is one frame with two opponents.

```json
{"sequence":"match01-round02","frame_id":77,"tick":12809,"pov":"a","team":"CT","rgb":"77.png","labels":"77-ids.png","heads":"77-heads.png","players":[{"label":3,"player":"b","team":"T"},{"label":5,"player":"c","team":"T"}]}
```

Use consistent team identifiers for the POV and every player. Frame IDs must increase within each sequence and POV. Allies, the viewer and unlisted labels are ignored. An omitted head mask produces `unknown`. An empty head region for a known player produces `hidden`.

To include joint checks, add `eye` and optionally `clip_from_world` on each frame and `groups` on each player as described in [RAYS.md](RAYS.md). Use `--mesh map.mesh` with Awpy installed or `--triangles wall.json` for a small test scene.

## Coordinates

- `image` points to the 128 × 128 RGB screenshot in `images/`. It retains the original scene, including occluders and any other people inside the window. `cutout` points to the matching RGBA PNG in `cutouts/`. Only the selected player's visible pixels appear in the cutout. Transparent pixels have zero RGB. Both images share one set of crop coordinates.
- A source mask qualifies when it contains at least 10 visible pixels across all connected and disconnected regions of the target player. The count includes the head. An area of nine is rejected regardless of how large its bounding rectangle is.
- `annotations.jsonl` has one line per image pair. Join frames using `sequence`, `pov` and `frame_id`. `player` identifies the selected opponent. `tick` is the replay sample time when available. `depth_checked` indicates a test against recorded D16 depth. Optional `rays` contain the independent map checks.
- `body` covers the full visible silhouette. `head` covers only the visible region assigned to the head. Both have `pixels` measured before resizing, and `source` and `crop` measurements. Each measurement has `xywh` and `center`. A hidden head has zero pixels and null measurements. An unknown head has a null count and null measurements.
- Coordinates start at the upper left, X right and Y down. `[x,y,w,h]` spans columns `x` through `x+w-1` and rows `y` through `y+h-1`. The centre is `[x+w/2, y+h/2]` in pixel-edge coordinates. For example, `[32,16,8,16]` has centre `[36,24]`.
- `frame_wh` gives source width and height. `window_xywh` records the square window chosen independently for each player and frame. Each axis is sampled uniformly over all integer origins that contain the visible silhouette and fit inside the frame. Near an edge this range can shrink to a single position. For an unusually narrow source axis, the entire axis is kept and any unavoidable missing area is neutral grey in the screenshot and transparent in the cutout.
- Small subjects retain native resolution. For spans above 128 pixels, the longer edge fits the output and `scale` reports the reduction. The same groups of source pixels are used to resize both files. The screenshot averages all colours and the cutout averages visible player colours with alpha indicating coverage. Crop boxes are measured after projection.
- `summary.json` marks successful completion. It contains the number of frames, sequence/POV pairs, crops, rejected small masks, head states and frame flags. `smoke_partial` means an uncertain enemy was omitted while another remained eligible. An interrupted export may have partial files. Use a fresh output directory when restarting.

## Tests

The portable tests create all sample data in temporary directories.

```sh
python -m unittest discover -s tests -v
```

In the [capture environment](CAPTURE.md), with the renderer checkout on `PYTHONPATH` and Awpy installed, run all tests including GPU, video and Parquet checks.

```sh
FRAMESIFT_GPU_TEST=1 python -m unittest discover -s tests -v
```

The synthetic checks verify logic and alignment under controlled conditions. Review real clips against the recording before relying on the results, especially for transparent materials, partial occlusion and moving silhouettes.
