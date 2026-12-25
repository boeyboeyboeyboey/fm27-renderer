# FM27 Live Unreal Engine 5 Renderer

A real-time companion renderer that streams live 3D match state out of Football Manager 27 (Unity) over Windows shared memory and renders the match in Unreal Engine 5.8.

FM27 continues to run the match simulation, AI, and animation. A C# BepInEx plugin reads player poses, ball state, camera, kits, weather, score, and stadium metadata every frame without touching game files, saves, or DRM. A separate Unreal Engine 5.8 C++ plugin receives the stream and draws the match with hardware ray-traced Lumen, Virtual Shadow Maps, MegaLights, 3D turf, instanced crowds, and user-supplied stadium, kit, and face packs.

> Work in progress, built solo on a $0 asset budget (RTX 2070 SUPER, 8 GB VRAM). No proprietary FM27 files or third-party asset packs are included in this repository.

## Side-by-side comparison

12-second clip from the same Tottenham v Newcastle match, frame-synced. Top: stock FM27 in Unity. Bottom: this Unreal Engine 5.8 renderer.

https://github.com/user-attachments/assets/b812a88e-dfad-4b97-a22a-1d866265d5c4

Same match, same frame, same Cinemachine camera angle (Tottenham v Newcastle). Left: stock FM27 in Unity. Right: this Unreal Engine 5.8 renderer.

![Side-by-side open play comparison between Stock FM27 and Unreal Engine 5.8](docs/images/comparison_open_play.jpg)

![Side-by-side roof shadow and crowd comparison between Stock FM27 and Unreal Engine 5.8](docs/images/comparison_roof_shadow.jpg)

## Lighting, weather, and broadcast detail

The UE5 scene drives daylight, golden hour, night floodlights, overcast, rain, wet turf puddles, and multi-shadow stadium lighting from match state.

![Daylight, golden hour, night floodlights, and rain weather presets](docs/images/weather_lighting_grid.jpg)

![Daylight and night floodlight multi-shadow broadcast zoom on players](docs/images/players_day_night.jpg)

## Architecture

```text
Football Manager 27 (Unity 6000.3, URP, IL2CPP)
  match simulation + animation (unchanged)
       |
       |  BepInEx 6 / Harmony postfix hooks (C#, src/FM27Gate1Probe)
       |  reads: 50 entities x 35 active bones, ball, clock/score,
       |         Cinemachine camera, kits, appearance, weather, stadium ID
       v
  Windows memory-mapped file: Local\FM27_LiveBridge_v2
  420,096 bytes | lock-free seqlock | 8-slot frame ring buffer
       |
       v
Unreal Engine 5.8.4 (separate process, DX12 / SM6)
  C++ plugin FM27LiveBridge (ue5/FM27Gate2/Plugins/FM27LiveBridge)
    - shared-memory reader -> coordinate conversion & 35-bone retargeter
    - 50-actor UFM27PoseableMeshComponent pool with foot-lock IK
    - runtime glTF stadium & async face-scan loader (glTFRuntime)
    - HLSL turf, cloth, skin, hair, VAT crowd, weather, LED boards
  -> live UE5 window, or lock-step 60 fps offline render from recorded clips
```

### Why two processes and shared memory

FM27 runs in Unity and owns the simulation window, so Unreal cannot be embedded in-process. Streaming bone poses out of FM27 avoids rebuilding Sports Interactive's animation state machine or touching copyrighted animation assets, while keeping the football simulation identical to the stock game.

The writer on FM27's main thread never blocks waiting for Unreal. It writes into an 8-slot ring buffer guarded by a sequence counter (odd while writing, even when committed). The C++ reader copies the newest complete slot and discards torn reads.

## Key engineering details

### Cross-engine pose retargeting and motion polish (C++)
- Unity (+X right, +Y up, +Z forward, metres) to Unreal (+X forward, +Y right, +Z up, centimetres) cyclic permutation for players, ball, and camera, with zero mirroring.
- Fixed 50-slot `UFM27PoseableMeshComponent` pool writing directly into `BoneSpaceTransforms` instead of Animation Blueprints, keeping bridge tick compute around 0.7 to 1.0 ms per frame.
- Per-tick slerp/lerp pose interpolation bridges FM27's ~22.5 Hz pose updates to 60 fps output.
- Analytic two-bone leg IK with foot locking (planted below 165 cm/s, forward knee-pole guard, pelvis drop compensation) reduced measured sole-height error from 3.41 cm to 0.16 cm and foot slip from 2.13 cm to 1.12 cm across 2,554 stance samples.
- Inertial torso banking and head/neck ball tracking.

### Deterministic offline asset converters (Python)
Because community packs cannot be redistributed, users convert their own local downloads offline with zero manual cleanup:
- Stadiums (`src/fm27_to_ue5/stadium_to_glb.py`): parses Unity `.bundle` files via UnityPy, fixes handedness, triangle winding, non-uniform scales, and pitch alignment, deduplicates materials, and computes near-side roof cutaway planes so gantry cameras see through low roofs while keeping roof shadows. Verified across 379/379 bundles (0 failures).
- Player head scans (`src/fm27_to_ue5/rfh_to_glb.py`, `rf_eyes.py`, `facepack.py`): unpacks custom `.rfh` head scans into 7-joint skinned glTF meshes matched to five body-type neck collars, and detects eye openings from a front depth buffer to place eyeballs automatically. Verified across 11,492 heads (0 conversion errors, 99.82% eye placement), loaded asynchronously at runtime.
- Per-club scoreboards (`src/fm27_to_ue5/stadium_boards.py`): renders club-specific stadium boards and live score/goal reactions.

### Procedural UE5 scene and shaders (Python + HLSL)
- The Unreal map (`Map_Gate3_Live`), materials, and procedural meshes (turf blades, spectator meshes, vertex-animation crowd textures, flags, corner flags, knit/seam textures) are generated by scripts in `src/ue5_gate3/`.
- Broadcast turf combines a base thatch/soil/puddle plane (`M_Gate3_BroadcastTurf`) with 3D grass shells, clumps, and analytic SDF chalk lines.
- Kits print shirt numbers directly in the material shader (`M_Gate3_KitCloth`), apply screen-to-cloth colour calibration, baked cloth creases, moisture darkening, and GPU hem flutter.

## Repository layout

| Path | Language | Purpose |
| --- | --- | --- |
| `src/FM27Gate1Probe/` | C# (~2.6k lines) | BepInEx 6 plugin: Harmony hooks, shared-memory live emitter, F9 clip + camera recorder |
| `ue5/FM27Gate2/Plugins/FM27LiveBridge/` | C++ (~16k lines) | Unreal Engine 5.8 plugin: shared-memory reader, retargeter, leg IK, 50-actor pool, stadium/face/hair/weather/board managers |
| `src/fm27_to_ue5/` | Python (~17k lines) | Offline stadium and face-pack converters, replay streamer, screen recorder, scoreboard builders, unit tests |
| `src/ue5_gate3/` | Python (~30k lines) | UE5 scene and HLSL material builders, Blender mesh prep, verification harnesses, 60 fps footage renderer, comparison compositor |
| `src/ue5_gate2/` | Python (~1.1k lines) | Early offline prototype tools |
| `docs/images/` | JPEG | Curated comparison and rendering stills |

## Current status and known limits

- End-to-end live streaming works from FM27 to UE 5.8 in real matches, and offline 60 fps capture works from recorded match clips.
- On an RTX 2070 SUPER (8 GB VRAM), live UE5 Editor rendering with hardware ray-traced Lumen and MegaLights runs around 19 to 21 fps at 1080p; performance tuning and a packaged Windows build are planned for a later phase.
- Player animation timing and movement still come from FM27; the renderer upgrades presentation and smooths foot contact rather than replacing match animation.
- `src/ue5_gate3/package_program.py` packs the project into a program that runs without the editor. It is for local use only, because the player bodies inside must not be redistributed.
- Running the project locally requires a legal Steam copy of Football Manager 27, BepInEx 6 (Unity IL2CPP x64), Unreal Engine 5.8, and user-supplied local asset packs (nothing copyrighted is shipped here).

## Credits and disclaimer

This is an independent personal project and is not affiliated with, endorsed by, or connected to SEGA or Sports Interactive. Football Manager is a trademark of Sports Interactive Limited. All game simulation, match data, and stock comparison footage belong to their respective owners.

Third-party tools and assets referenced by the pipeline (not bundled in this repository):
- [glTFRuntime](https://github.com/rdeioris/glTFRuntime) (MIT License) for runtime glTF loading in Unreal Engine.
- [BepInEx 6](https://github.com/BepInEx/BepInEx), [Harmony](https://github.com/pardeike/Harmony), [UnityPy](https://github.com/K0lb3/UnityPy), Blender, and FFmpeg.
- [Khaki short-sleeved shorts sports suit](https://sketchfab.com/models/85f2874cf24c4066aaf450ca9d382096) by Style3D CG (CC Attribution) used for player shorts.
- [AmbientCG](https://ambientcg.com) (`Grass001`, `Grass004`, `Ground037`, `Fabric048`, CC0) and [MakeHuman Community `hair01`](https://static.makehumancommunity.org/assets/assetpacks/hair01.html) (CC0).
- [NASA POWER](https://power.larc.nasa.gov/) climatology data (MERRA-2 dew point table) used for climate-driven kit moisture.
- Epic Games MetaHuman Core Data (used locally under the Unreal Engine EULA; never committed or redistributed).
- Community stadium, kit, and face packs (BassyBoy Stadium Megapack, Sortitoutsi 3D Kits, RealFaces) are loaded strictly from the user's own local folders and are never bundled.

## License

Original source code in this repository is licensed under the [MIT License](LICENSE).
