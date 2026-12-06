# User view visuals

What a **person** sees and what a **drone camera** sees are now two different looks of the same scene.

| | Person cameras (Game view, Scene view) | Drone cameras and find captures |
|---|---|---|
| Facades and roofs | 1024 px textures, normal maps, glossy windows | original 512 px textures, unchanged |
| Ground | painted streets, pavements, curbs, courtyard grass | original flat green |
| Crash sites | smoke, fire, embers, flickering fire light, dents, burnt car, scorch, oil, skid marks, glass, debris | cars only |
| Post | SMAA, a bit of contrast, saturation and bloom | none (as before) |
| Render cost | a few hundred particles, ~5 point lights, 1 extra quad | **the same as before** |

The only change both see is that the crashed cars are knocked out of line (yawed, tilted, sometimes on their side or roof).
That is geometry only and costs nothing to render. Turn it off with `UserViewVisuals > Pose Cars As Crashed`.

## How it works

* `ViewSplit` hooks URP's `beginCameraRendering`, which runs before culling.
  A camera that draws to the screen counts as a person; a camera that renders into a texture counts as a machine.
  A `ViewSplitCamera` component overrides that guess.
  * Machine cameras get `UserViewOnly` removed from their culling mask, the original materials and meshes, and no fire lights.
  * Person cameras get the upgraded materials, the dented meshes and the lights.
  * The swap runs only when the camera type changes, so about twice per frame however many drones render.
* `DroneTrainingBridge` also removes the `UserViewOnly` layer from the drone cameras and the find-capture camera explicitly, and tags them `ViewSplitCamera` (Machine).
  To give the six HD find renders the nice look, set `Capture Sees User Visuals`.
* `UserViewVisuals` (the object of the same name in `SampleScene`) builds everything at Play, one frame after `Start`.
  By then `DroneTrainingBridge` has added its colliders and recorded its targets.
  Nothing is written into the scene.
  * The city materials are matched by name: `M_Facade_*`, `M_Roof`, `M_Buildings` and `M_Ground`.
  * Crash sites are found by name prefix (`CarCrash`). Each gets a `CrashSiteDresser`.
    Its random choices are seeded by the object's name, so a crash looks the same every run.
  * The ground map is painted from rays cast down onto the city: about 135 k rays and a 1200×800 texture, once at start (a few hundred ms).

## Warszawa scene

`Assets/Scenes/Warszawa.unity` is a copy of `SampleScene` with `Assets/Assets/warszawa.fbx` in place of the Łódź model.
It has the same drone bridge, crash sites, people, emergency vehicle and launch point, and the same person/drone split.

* **Scale.** The model is about 1:35 (one model unit is roughly 35 m; the whole map is 150 units).
  It sits under `Warszawa City (x6)`, scaled ×6, so buildings (3.6 units tall) and streets come out about the size of Łódź's next to the same cars and people.
  The map is about 900 × 820 units, with the ground at y = 3.4 as in `SampleScene`.
  If you change the scale, move the targets again.
* **Targets** were moved onto Warsaw streets: 8–10 units or less for most, 13 for the launch point.
  They keep their layout from `SampleScene`.
  The positions are in `Tools/UserViewVisuals/warszawa_placements.json`; `make_warszawa_scene.py` rebuilds the scene from `SampleScene`.
* **Roads (both views).** map2model raises every road as tall as the buildings, which is right for a 3D print and wrong for flying.
  `Map2ModelCity` (its own object in the scene) lowers the road slabs onto the ground in `Awake`, before the bridge adds its colliders.
  This is the one change the drones see. It only moves vertices: same triangles, same materials, same cost.
  Turn it off with `Flatten Roads`.
* **What people see** (person cameras only, built at Play):
  * The model has no UVs, so `CityRemesher` builds a person-view copy of the mesh with UVs:
    * cream, grey or brick facades per building (very tall buildings are grey), 0.6 units per storey;
    * roofing on the roofs;
    * asphalt on the main roads.
  * **The cones are trees**, with a light foliage texture (leaf clumps, darker at the base), smooth shading, and three slightly different greens.
  * The ground is painted as for Łódź, but `Parks Reach Walls` is on: open areas wider than about 9 units are grass up to the pavements, and narrower gaps between blocks are streets.
    Trees and roads do not count as buildings for the ground map.
* **What drones see:** the original model in its two flat colours (with flat roads), no textures, no extra draw calls.
* **Quirks of the model:**
  * Only main roads exist as geometry. Side streets are just the space between blocks, which the ground map paints.
  * Railway lines are part of the roads and get asphalt.
  * Most buildings have the same height. That comes from the map data.
* **Start-up:** analysing 445 k triangles, building the person mesh and painting the 2048 px ground (about 470 k rays) happen once at Play.
  It should take a few seconds; not measured, since no Unity was available here.
  `Ground Rays Per Unit` and `Ground Pixels Per Unit` trade detail for time.
* `warszawa.fbx` is imported with Read/Write on (needed for the above), without its camera and light, and without import-time colliders (the bridge adds them).

## Settings (UserViewVisuals component)

* `Better City Textures`, `Ground Map`, `Crash Sites`, `Screen Post Processing`: master switches.
* `Fire Probability`: the share of crash sites that burn. The others only steam.
* `Smoke Amount`, `Fire Amount`, `Fire Lights`: tone it down for slower machines.
* `Ground Pixels Per Unit`, `Pavement Width`, `Ground Grain Size`, `Ground Rays Per Unit`, `Square Distance`, `Min Street Gap`, `Parks Reach Walls`: the painted ground.
* `Floor Height`, `Roof Tile Size`, `Road Tile Size`, `Tree Max Width`: texturing of untextured models (Warszawa).

## Notes

* The visuals appear in Play mode only.
* Dented cars in a **build** need Read/Write on the car models. It is enabled for the models in `Awbmecreations/.../Models`.
* If you turn on the GPU Resident Drawer in the URP asset, check that the person/drone material swap still shows.
  It caches materials on the GPU. It is off in this project.
* All textures are procedural (no third-party art). To regenerate them, run these from the project folder:
  `python3 Tools/UserViewVisuals/gen_textures.py Assets/UserViewVisuals/Textures x`, then `python3 Tools/UserViewVisuals/gen_assets.py .`
  `gen_assets.py` rewrites the materials and `.meta` files; their GUIDs are derived from the paths, so they stay the same.
