# Unity training environment

The C# scripts here turn a Unity scene into a training ground for the fly-brain
controller. Python drives training via ML-Agents' low-level API
(`flybrain/envs.py: UnityPatrolEnv`). `mlagents-learn` is **not** used, because the
network is custom (connectome-constrained) and is trained in stages.

> The scripts were written against the ML-Agents C# API (`Agent`, `VectorSensor`,
> `ActionBuffers`, `CameraSensorComponent`) but have **not been compiled in a
> Unity project yet**. Expect small fixes on first import.

## 1. Project setup

1. Unity 2022.3 LTS or Unity 6. New 3D (URP or Built-in) project.
2. Package Manager → *Add package by name* → `com.unity.ml-agents`. Install the Python
   `mlagents-envs` version that matches it (see the ML-Agents release table):
   ```bash
   pip install mlagents-envs
   ```
3. Copy `Assets/Scripts/*.cs` into the project's `Assets/Scripts/`.
4. **Project Settings → Time → Fixed Timestep = 0.025.**
5. If the project uses only the *new* Input System, set *Active Input Handling* to **Both**.
   The keyboard `Heuristic()` uses the legacy `Input` class.

## 2. Build the arena prefab

```
PatrolArena (empty)
├── Ground            terrain or large plane with a collider; varied textures (see §4)
├── AreaCenter        empty transform at the middle of the patrol area
├── Obstacles         empty + ObstacleSpawner (prefabs: trees, poles, buildings with colliders)
└── Drone             Rigidbody + small BoxCollider (layer "Drone")
    │                 DronePatrolAgent, Behavior Parameters, Decision Requester
    └── DownCamera    Camera, local rotation (90, 0, 0), Field of View 55.4 (vertical)
```

**Behavior Parameters** (on Drone)
- Behavior Name `DronePatrol`
- Vector Observation → Space Size **27**, Stacked Vectors 1
- Actions → Continuous **4**, Discrete branches 0
- Behavior Type `Default` (Python controls it during training)

**Decision Requester**: Decision Period **2** (with 0.025 s physics → 20 Hz decisions),
Take Actions Between Decisions ✓.

**Camera Sensor** component (on Drone): Camera = DownCamera, Width **128**, Height **96**,
Grayscale ✓, Compression PNG (or None for speed).

**DronePatrolAgent** fields: Area Center = AreaCenter; Ground Mask = everything except the
Drone layer (so the rangefinder raycast does not hit the drone itself); Ground (renderer)
and Ground Materials for texture randomisation; Sun = the directional light; Obstacles = the
spawner.

Duplicate the arena 8–32 times, spaced ≥ 600 m apart. Each copy is one parallel
environment; `UnityPatrolEnv.n` picks them up automatically.

### Geometry must match `BrainConfig`
| Unity | BrainConfig | Default |
|---|---|---|
| DownCamera vertical Field of View | `crop_fov_deg` | 55.4 |
| Fixed Timestep × Decision Period | `frame_dt` | 0.025 × 2 = 0.05 s |
| Camera sensor (grayscale) | eye takes the square centre crop | 128 × 96 |

## 3. Train

Build a standalone player (File → Build Settings → Linux/Windows). For headless Linux
servers, **don't use `-nographics`**: camera sensors need rendering. Run under a virtual
display (`xvfb-run`) or on a machine with a GPU.

```bash
# 0. synthetic optic-flow pre-training (no Unity needed)
python -m flybrain.train vision-synthetic --iters 2000 --extent 8 --out checkpoints/vision_synthetic.pt
# 1. vision fine-tuning on Unity images
python -m flybrain.train vision  --env unity --unity-exe Builds/Patrol.x86_64 --init checkpoints/vision_synthetic.pt --iters 1000 --out checkpoints/vision.pt
# 2. imitation of the classical patrol controller (DAgger)
python -m flybrain.train imitate --env unity --unity-exe Builds/Patrol.x86_64 --init checkpoints/vision.pt --iters 60 --out checkpoints/imitate.pt
# 3. PPO in obstacle-rich, windy, randomised scenes
python -m flybrain.train ppo     --env unity --unity-exe Builds/Patrol.x86_64 --init checkpoints/imitate.pt --iters 2000 --out checkpoints/ppo.pt
python -m flybrain.train evaluate --env unity --unity-exe Builds/Patrol.x86_64 --init checkpoints/ppo.pt
```

Leave out `--unity-exe` to connect to the Editor (press Play when prompted). This is useful
for debugging, but slow.

## 4. Domain randomisation (what to vary so it transfers to the real drone)

Already in the agent: start pose, patrol area size, patrol altitude (20–40 m), sun intensity
and direction, ground material, wind, velocity-sensor bias / scale error / noise, gyro bias,
compass noise and drop-out (20 % of episodes fly without a compass), and position-estimate noise.

Worth adding in the scene: several ground types (grass, gravel, asphalt, roofs, water,
snow); terrain relief; moving objects (people, vehicles) for the novelty detector; camera
exposure / blur / noise post-processing; fog. The photoreceptor gain control makes the
brain fairly robust to contrast and brightness, but texture *statistics* (spatial frequency
content) matter for motion vision, so vary them.

## 5. Reward

The terms are the same as `REWARD` in `flybrain/envs.py` (keep both in sync):
progress towards the waypoint (+0.5 /m), waypoint reached (+2), altitude error (−0.02 /m/step),
action jerk (−0.05·|Δa|²), crash or collision (−10, episode ends), leaving the area by > 40 m
(−10, episode ends). Optional: `rCoveragePerCell` rewards newly photographed 5 m cells.
