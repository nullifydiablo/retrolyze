# Offline point visibility

Use `--rays` with `python -m framesift capture` to include geometry checks in the
crop annotations. For independent checks on recorded 3D samples, run the
standalone module below from `tools/framesift`.

## A small reproducible example

Save a square wall built from two triangles as `wall.json`.

```json
[
  [[1,-1,-1],[1,1,-1],[1,1,1]],
  [[1,-1,-1],[1,1,1],[1,-1,1]]
]
```

Save this single line as `frames.jsonl`. These are synthetic test points.

```json
{"frame_id":42,"eye":[0,0,0],"groups":{"samples":[[2,0,0],[2,3,0]],"near":[[0.5,0,0]]}}
```

```powershell
python -m framesift.raycast --triangles wall.json --input frames.jsonl
```

The wall blocks the first sample. The second passes around it. The near point
lies in front of it. Expect `samples.clear` to be `[false,true]` and `near.clear`
to be `[true]` under `groups`. This reference implementation only needs NumPy.

## Check a recorded sequence

Use an [Awpy collision mesh](https://awpy.readthedocs.io/en/latest/visibility.html)
matching the recording's map version. The renderer uses Awpy 3.3.0.

```powershell
python -m framesift.raycast --mesh assets/maps/de_inferno.mesh --input recorded.jsonl --output rays.jsonl
```

Alternatively, `--map de_inferno --version 2000873` selects an existing Awpy
cache entry. Omitting `--version` selects the newest cached copy of that map.
The command loads geometry once and never downloads it. Input and output
default to stdin and stdout. Use a new output path. A failing run reports the
input line and can leave completed rows in the file.

Provide one JSON object per line with the recorded camera `eye` and named
`groups` of sampled points from the same frame. Coordinates are world XYZ
in Hammer units, Z up. Use observed points for each group, such as head or
left arm. The module makes no assumptions about anatomy. Optional `frame_id`
passes through. Optional `clip_from_world` is a 4×4 array of rows multiplying
the column `[x,y,z,1]`. Normalized X and Y span −1 to 1 and depth spans 0 to 1.

- `clear` records the result against static geometry for each point, in order.
- `in_view` checks the camera bounds. Without a matrix it is `null` and
  `fov_applied` is false.
- `visible` requires a clear segment and, if supplied, a passing camera check.
  Each group reports `visible_count`, `point_count` and `any_visible`.
  Empty groups have zero samples. Frame `any_visible` combines all groups.

By default the test omits 0.001 world units at each endpoint to avoid surface
contact. Adjust with `--endpoint-epsilon`. Segments with no remaining interior
are clear. The NumPy reference counts hits from both sides and at shared edges.
It ignores degenerate or coplanar triangles. Awpy uses its own floating-point
intersection rules.

**A clear sample cannot establish visible pixel area.** These checks omit
smoke, moving doors, other characters and the viewer's foreground model.
A visible outline can also extend past a blocked sample. Use the rendered
instance mask for pixel counts and crops.
