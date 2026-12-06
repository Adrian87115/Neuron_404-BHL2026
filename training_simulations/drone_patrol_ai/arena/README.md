# Obstacle arena benchmarks

Two benchmarks share the same Unity package (`unity/DroneArena/`):

* **Exploration** (`python -m arena.explore`): explore new ground and don't crash. Compares the
  regular controller, the regular fly brain (bottom camera) and the **new two-camera fly brain**.
  See the next section.
* **Patrol** (`python -m arena.run`): the waypoint benchmark further down.

## Exploration: regular controller vs fly brain vs two-camera fly brain

| Pilot | Cameras | Training |
|---|---|---|
| **Regular controller** | none, flies to its goals | none, no obstacle avoidance |
| **Fly brain (bottom camera)** | bottom | imitation of the regular controller, then PPO |
| **Fly brain 2 cameras + explore** | bottom + front | front-eye danger read-out (fitted in seconds), imitation of a teacher that avoids towers, then PPO on the exploration reward |
| Teacher (`--teacher`, optional) | none, **knows the map** | reference: what perfect avoidance with this planner looks like |

* **Task:** a frontier planner gives every pilot the nearest unexplored ground as its goal.
  Reward: + new ground seen by the bottom camera, − crash (hitting a tower, the ground or another
  drone, or leaving the arena ends the episode).
* **Front camera:** pitched 15° down (`--front-pitch`). The front eye shares the connectome weights
  with the bottom eye. Looming sectors (left / centre / right) feed a danger read-out, fitted
  from map-based labels. In flight, the brain uses only its cameras.
* **Maps:** `explore-train` and `explore-eval`, 34 towers each, different layouts.

```bash
python -m arena.explore                       # Unity Editor: press Play first
python -m arena.explore --unity-exe <build>   # standalone build (faster)
python -m arena.explore --env mock            # no Unity
```
Options: `--budget smoke|quick|standard` (default `quick`), `--teacher`, `--n-envs`, `--front-pitch`,
`--skip-train --out runs/<folder>`.

Output in `runs/explore-<time>/`:
* `results.md`, `results.json`: table and raw numbers
* `comparison.png`: new ground per minute, crashes per minute (by cause), metres flown
* `coverage_over_time.png`: share of the map explored over time
* `coverage_maps.png`: each pilot's flights over the map, with explored area, towers and crashes (x)
* `training.png`: reward and crashes per training iteration, for both fly brains

In Unity, **C** switches the camera preview between the bottom and front camera.

---

# Patrol: classical controller vs fly brain vs plain RL

A plug-and-play benchmark for the hackathon. One Python command trains two learned
pilots on a procedural obstacle map in Unity, then compares them with the classical
controller on a **different map none of them has seen**.

| Pilot | What it is | Training |
|---|---|---|
| **Classical controller** | the waypoint follower from `drone_ai/` (the imitation expert) | none (reference) |
| **Fly brain (imitation)** | connectome fly brain, starting from `checkpoints/ppo.pt` | DAgger imitation of the classical controller on the training map |
| **Fly brain (imitation + PPO)** | the same brain after RL fine-tuning | + PPO on the task reward |
| **Plain RL** | generic MLP (no fly-brain structure), same observations and actions | PPO only, from scratch, same number of environment steps as the fly brain |

## The maps (`arena/maps.py`)

200 × 200 m of flat textured ground with:
* **blocks**, 3 to 10 m tall: below patrol height, they only change the height above ground
* **towers**, 28 to 45 m tall: taller than the patrol height (15 to 25 m), so they are real obstacles
* a launch pad in the south-west corner

`train` (seed 1) and `eval` (seed 2) have different layouts. Python generates the map
and sends it to Unity over the bridge, so both sides always agree, and switching
maps needs no scene change.

## Run it (Unity)

1. Create a new **Unity 6** project (*Universal 3D* or *3D Built-in*), or open any existing one.
2. Copy `unity/DroneArena/` into the project's `Assets/` folder. On first import it creates
   and opens the scene `Assets/DroneArena/DroneArena.unity`; otherwise use
   *Drone Arena → Open Arena Scene*.
3. Press **Play**. The top-left text says `waiting for Python on 127.0.0.1:5150`.
4. In a terminal:
   ```bash
   cd drone_patrol_ai
   pip install -r requirements.txt
   python -m arena.run
   ```
   Python connects, Unity builds the training map with 8 drones, and training starts.
   **Tab** cycles the drone the view follows, **P** toggles that drone's camera image.
5. Results land in `runs/<date-time>/`: `results.md` (table), `comparison.png`,
   `training.png`, `results.json`, and the checkpoints.

**Faster: a standalone build.** It renders without the Editor's overhead.
*Drone Arena → Build Training Player*, then:
```bash
python -m arena.run --unity-exe path/to/Builds/DroneArena/DroneArena.exe
```
The Console prints the exact command after the build. On a Linux server, add `--xvfb`.

## Budgets

| `--budget` | imitation | PPO (fly) | PPO (plain RL) | evaluation | time with the mock* |
|---|---|---|---|---|---|
| `smoke` | 1 iter | 1 iter | 2 iters | 60 steps per pilot | < 1 min |
| `quick` (default) | 8 iters | 12 iters | 18 iters | 600 steps per pilot | ~4 min |
| `standard` | 20 iters | 40 iters | 56 iters | 1200 steps per pilot | ~12 min |

\*Measured on a 4-core CPU with the Python stand-in world. Unity adds rendering time
(about 8 cameras × 128×96 per step), so expect up to 2× that in a build and more in the Editor.
You can override any number: `--imitate-iters 15 --ppo-iters 30 --eval-steps 900`.

Other options:
* `--ground-start`: start on the launch pad, so pilots must learn take-off (slower to learn).
  The default starts at patrol height.
* `--skip-train --out runs/<folder>`: re-evaluate existing checkpoints.
* `--n-envs 16`: more drones at once.

## No Unity? Smoke test with the Python stand-in

```bash
python -m arena.run --env mock --budget quick
```
`sim/unity_mock.py` speaks the same protocol and builds the same map. Collisions and height
are exact, but it only draws the ground texture and brightened roofs, not a real 3-D view.
Use it to check the pipeline and as a backup chart if Unity misbehaves on demo day.

## Reading the results

* **waypoints / min**: patrol progress. The classical controller is the ceiling here.
* **crashes / min**, split into hit / drone / left area: the classical controller has
  **no obstacle avoidance**, so it flies into towers. Watch whether PPO reduces collisions.
* **m flown / min**: separates "safe because it's good" from "safe because it barely moves".
  A pilot that hovers never crashes but also never patrols.
* Plain RL with a hackathon budget mostly learns not to fall. That is the point of the
  comparison: imitation gives the fly brain a head start that pure RL cannot match in minutes.

## Files

```
arena/maps.py        procedural train / eval maps (sent to Unity)
arena/rl_agent.py    plain-RL baseline (MLP), same interface as FlyBrain
arena/run.py         the whole pipeline: train, evaluate, report
unity/DroneArena/    copy into Assets/: Runtime/DroneArenaBridge.cs (map + bridge + cameras),
                     Editor/DroneArenaSetup.cs (scene setup, build menu)
```
