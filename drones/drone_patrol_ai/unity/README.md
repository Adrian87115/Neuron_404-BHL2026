# Training in the Unity scene

The fly-brain controller trains in the Unity project **`Unity/Musca_BHL2026`**: the
Narutowicza street model with buildings, crashed cars and people. Python and Unity
talk over a plain TCP socket. **ML-Agents is not used**: no Unity package, no
`mlagents-envs`, and no Python version pin.

```
 Python (flybrain/train.py)                          Unity (DroneTrainingBridge.cs)
 ───────────────────────────                          ──────────────────────────────
 brain -> action (forward, right, up, yaw)
 flight-controller model + wind  -> new pose  ──S──►  sweep each drone to its pose,
                                                      stop at the first collision,
 rewards, routes, termination, expert,       ◄──O──   height above ground (raycast),
 sensor noise, observations                           targets in view, camera images
```

Unity is the 3-D world: it renders each drone's downward camera, measures height above
whatever is below it (street, roof, car, like a rangefinder) and detects collisions.
Everything else runs in Python, with the same code as the Python simulator (`PySimPatrolEnv`).
So both backends train exactly the same task, and the reward constants live in one place
(`REWARD` in `flybrain/envs.py`).

## 1. Open the project

1. Open `Unity/Musca_BHL2026` with Unity **6000.6** (the version in
   `ProjectSettings/ProjectVersion.txt`; any Unity 6 should work).
2. Open `Assets/Scenes/SampleScene`. It already contains a **`DroneTraining`** object with
   the `DroneTrainingBridge` component. For another scene, use
   *Tools → Drone Training → Add Training Bridge To Open Scene*.
3. Press **Play** without Python running. One drone appears above the city. Fly it with
   **W/S** (forward/back), **A/D** (sideways), **R/F** (up/down) and **Q/E** (yaw). The top-left
   corner shows its camera, which is exactly what the brain sees. Check that the
   height-above-ground readout changes over roofs: then the colliders are in place.

Already set in the project: the city FBX imports with colliders (`addColliders: 1`), and
*Run In Background* is on. The bridge adds MeshColliders to any remaining collider-less
meshes of the city and of the target objects at start-up.

## 2. Train from the Editor

```bash
cd drones/drone_patrol_ai
pip install -r requirements.txt
python -m flybrain.train vision  --env unity --init checkpoints/vision_synthetic.pt --iters 1000 --out checkpoints/vision_unity.pt
```

Python prints `waiting for the Unity Editor on port 5150 ... press Play`. Press Play: the
drones appear (8 by default, `--n-envs`), Python starts flying them and the Main Camera
follows drone 0. The remaining stages work the same way:

```bash
python -m flybrain.train imitate  --env unity --init checkpoints/vision_unity.pt  --iters 60   --out checkpoints/imitate_unity.pt
python -m flybrain.train ppo      --env unity --init checkpoints/imitate_unity.pt --iters 2000 --obstacles 15 --out checkpoints/ppo_unity.pt
python -m flybrain.train evaluate --env unity --init checkpoints/ppo_unity.pt
python -m flybrain.train watch    --env unity --init checkpoints/ppo_unity.pt      # just fly; finds -> ./captures
```

Stage 0 (`vision-synthetic`) needs no simulator. The existing `checkpoints/*.pt` were
trained in the Python simulator and are good starting points.

The Editor is convenient but slower than a build: it answers Python for at most
`frameBudgetMs` (50 ms) per rendered frame, then draws the Game view.

## 3. Train with a standalone build (faster, can run headless)

1. *File → Build Profiles*: choose Windows, Linux or macOS.
2. *Tools → Drone Training → Build Training Player (current platform)*. This writes
   `Unity/Musca_BHL2026/Builds/MuscaTraining/`.
3. Let Python start the player:

```bash
python -m flybrain.train ppo --env unity --unity-exe ../../Unity/Musca_BHL2026/Builds/MuscaTraining/MuscaTraining.x86_64 \
       --init checkpoints/imitate_unity.pt --iters 2000 --obstacles 15
```

Python starts the player with `-bridgePort <port> -bridgeQuitOnDisconnect`; the player
quits when training ends. On macOS pass the binary inside the bundle
(`MuscaTraining.app/Contents/MacOS/MuscaTraining`). On a Linux server without a display, add `--xvfb` (needs `apt
install xvfb`). Do **not** use `-nographics`: the cameras must render. For several runs at
once, give each a different `--unity-port`.

## 4. What Python randomises (domain randomisation)

Per episode and drone: patrol area (inside the city, at least 20 m from its edges), patrol
height (20–40 m above ground), start pose, wind, velocity-sensor bias, scale error and noise,
gyro bias, compass noise and drop-out (20 % of episodes), position-estimate noise, image
gain and pixel noise.
Every 1200 steps, for the whole scene: sun intensity and direction, and with `--obstacles N`
up to N random poles 5–45 m tall (taller than the patrol height, so the brain must learn to
avoid them; the expert does not).

## 5. Search targets and finds (hdjpeg + renders sent to Python)

**Targets.** Every object whose name starts with `CarCrash`, `Human`, `Banana Man`, `male`
or `Emergency`, plus every `EventObject`, is a search target (`targetNamePrefixes` on the
bridge). Targets without an `EventObject` get one at start-up (`addEventObjectsToTargets`).
That one has no hdjpeg, so add `EventObject` to the prefabs (`CarCrash (2)`, `Human`, ...) and
assign their **Hdjpeg** texture to have real pictures sent.

**Finding.** Each `EventObject` adds an upright trigger column, 8 m radius and 60 m tall
(`detectionRadius`, `detectionHeight`), so drones flying over it at patrol height enter it.
Every training drone carries a `Searcher`, a kinematic `Rigidbody` and a small collider.
When a drone enters the column:

1. `EventObject.OnTriggerEnter` (this replaces the old `Searcher.OnCollisionEnter`) calls
   `Searcher.Fetch`. The Searcher fetches the object's `hdjpeg` and raises its events
   (`OnEventObjectEntered`, `OnHdJpegFetched`).
2. `DroneTrainingBridge` renders **six HD views around the object, every 60°**: camera
   bearings 0, 60, …, 300° clockwise from north, 30° above the horizon, at least 8 m away
   (moved closer if a wall is in the way), looking at the object's centre. Each is encoded as
   JPEG. Size and quality are 1920×1080 at quality 92 by default (`capture_size`, `jpeg_quality`
   in `UnityBridge`).
3. The hdjpeg comes as JPEG bytes: in the Editor the original `.jpg`/`.jpeg` file unchanged,
   otherwise a re-encoded copy at quality 95. The hdjpeg and the six renders go to Python with
   the reply to the same step.

While connected, physics runs in lockstep with Python (`Physics.Simulate` once per control
step), so the trigger fires in the step that caused it. Each drone reports an object once per
episode. A new episode that starts inside the same column reports it only after the drone
leaves and re-enters, as with any `OnTriggerEnter`.

**In Python**, finds arrive in `info["finds"]`, one dict per find:
`{agent, object, meta, hdjpeg (bytes, or None if none attached), renders: [6 x JPEG bytes]}`.
`meta` holds the positions, angles, distances and image size. With `--capture-dir DIR` (or the
`capture_dir` argument of `UnityPatrolEnv`), each find is saved as
`DIR/<n>_drone<k>_<object>/hdjpeg.jpg, render_000deg.jpg … render_300deg.jpg, meta.json`.
`watch` saves to `./captures` by default and prints each find. Rendering six HD images
takes a moment, so for long training runs pass `--no-captures`, which makes Unity skip finds.
Without Python (keyboard mode), finds are logged in the Console. In both modes the last
find's images show along the bottom of the Game view.

The camera-based target count is separate (`info["targets_found"]`: targets newly inside the
drone's camera view). It earns no reward by default; set `REWARD["target"]` in
`flybrain/envs.py` (e.g. `1.0`) to train a searcher.

## 6. Settings that must match

| Unity (`DroneTrainingBridge`) | Python | Default |
|---|---|---|
| `port` / `-bridgePort` | `--unity-port` | 5150 |
| camera vertical FOV (sent by Python) | `BrainConfig.crop_fov_deg` = FOV of the 96×96 centre crop | 55.4° |
| image size (sent by Python) | `CameraConfig(128, 96)` | 128 × 96 grey |
| step period | `UnityPatrolEnv.dt` = `BrainConfig.frame_dt` | 0.05 s (Python integrates the motion, so Unity's time step plays no part) |
| `ProtocolVersion` | `flybrain/unity_bridge.py: PROTOCOL_VERSION` | 2 (a test checks these constants) |

## 7. Testing without Unity

`sim/unity_mock.py` speaks the same protocol (flat textured ground, a box building, targets):

```bash
python -m sim.unity_mock --port 5150 &
python -m flybrain.train imitate --env unity --init checkpoints/vision.pt --iters 2
python -m pytest -q tests/test_unity_bridge.py
```

## Troubleshooting

* **Python waits forever**: Play is not pressed, the scene has no `DroneTraining` object, or
  the ports differ. The Unity Console logs `waiting for Python on 127.0.0.1:5150`.
* **Every episode ends in a crash right away, or the height reads 500 m**: the city has no
  colliders. Check the import setting *Generate Colliders* on `narutowicza_textured.fbx`.
  In a build, meshes without *Read/Write* cannot get runtime colliders (the Console says so).
* **No finds**: the object needs an `EventObject` (added automatically to name-matched
  targets) and the drone must fly within `detectionRadius` of it. Check that `--no-captures`
  is not set.
* **Camera preview black or garbled**: untick *Atlas Readback* on the bridge (renders and
  reads each drone separately).
* **The Editor stops serving when unfocused**: *Project Settings → Player → Run In
  Background* must be on (the bridge also sets it at start-up).
