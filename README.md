# retrolyze

**retrolyze is a native Windows C++17 app for exporting labelled screenshots from offline CS2 replays.** It follows living players through complete rounds. Each visible opponent gets a random 128 × 128 crop with the original scene, a matching transparent cutout and a record of the visible body and head measurements.

[Windows setup and build guide](tools/retrolyze/README.md) · [C++ source](tools/retrolyze/src) · [Tests](tools/retrolyze/tests)

## Start here

1. Open `retrolyze.exe` in the portable folder. Choose an unpacked `.dem` and click **Check plan**.
2. Close CS2 and keep Steam running. Click **Quick test** for a short capture. HLAE starts CS2 in a separate offline recording window. Never join a server in this session.
3. Inspect the screenshots and `annotations.jsonl`. Choose **Full export** for every planned view. Keep **RGB threads** on **Auto** for an initial run.

The app uses parallel video decoders, two PNG writers and one-view lookahead when disk space permits. A complete match may take hours because the game renders each camera and its visibility layers separately.

## What the measurements mean

An opponent needs at least ten visible source pixels in total. Disconnected visible parts stay together. A wall between an arm and a leg remains visible in the RGB crop and transparent in the cutout. Both files use the same window and labels. Large subjects scale down to fit. Each row describes the selected opponent, even if the RGB crop includes other people.

The annotated `tick` belongs to the recorded replay camera. The exporter saves its integer tick and fraction, per-player mask pixel counts and bounding boxes in both coordinate spaces. Optional map rays test recorded points against static geometry. The visible pixels determine which screenshots qualify.

Head regions use visible character materials. A covered or unrecognised head can have no box. Smoke, flash effects and skin variations can affect accuracy. A replay cannot recover the original monitor presentation timestamp.

## Project and credits

The Windows exporter in [tools/retrolyze](tools/retrolyze) runs without Python. The app, planning logic, threaded capture controller, mask processing, crop generation, PNG export and map raycaster are C++. The HLAE recording bridge uses JavaScript. A small Node adapter passes demo data from the native Rust parser to C++.

The earlier [FrameSift tools](tools/framesift/README.md) remain for compatibility, including the optional Linux renderer, image manifest importer and reference tests. The [original HUD documentation](README.upstream.md) covers the upstream project.

This repository is a fork of [cs-demo-ui](https://github.com/kauffinger/cs-demo-ui) by Konstantin Auffinger. [MIT licence](LICENSE) · [Third-party notices](THIRD-PARTY-NOTICES.md). See the [Windows guide](tools/retrolyze/README.md#credits) for the replay components and their sources. The repository contains no private demos, player images or game installations.
