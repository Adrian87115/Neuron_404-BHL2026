# Drone patrol AI

Onboard software for a drone that patrols ground from the air. It runs on the
drone's companion computer (e.g. Raspberry Pi 5 / Jetson Orin Nano) next to the
flight controller, and:

* flies either by **operator command** (mode `1`) or **by itself** (mode `0`, patrol route)
* estimates position from velocities + yaw rate (+ GPS / compass / camera when available)
* sends **images** (with georeferenced footprint and detections) and
  **accelerometer + gyroscope readings + position estimate** to the ground station
* keeps safety rules above the operator: link loss, low battery, geofence, altitude limits

```
            ┌─────────────────────────── DroneAI.step() (20 Hz) ───────────────────────────┐
 sensors ──►│ IMU output ─┐                                                                │
 (velocities│             │                                                                │
  yaw rate, │ Visual odometry ─► EKF [N, E, alt, heading, velocity bias] ─► nav state      │
  camera,   │ (image shift)      ▲ GPS  ▲ compass  ▲ rangefinder                           │
  options)  │                                                                              │
 operator ─►│ Safety supervisor ─► mode ─► manual / patrol / hover / return-home / land    │──► velocity setpoint
 commands   │                                 controller ─► limits + slew ─────────────────│    to flight controller
            │ Capture scheduler ─► detector ─► georeference ─► image packet ──────────────►│──► downlink
            │ telemetry packet (accel, gyro, position, uncertainty, mode, alerts) ────────►│    (TCP / file)
            └──────────────────────────────────────────────────────────────────────────────┘
```

## Quick start

```bash
pip install -r requirements.txt
python -m pytest -q -m "not slow"   # fast tests; drop the -m filter for the closed-loop ones
python -m sim.run_demo       # closed-loop simulation, writes ./out/
```

Using it on a drone:

```python
from drone_ai import DroneAI, SystemConfig, SensorFrame, OperatorCommand
from drone_ai.telemetry import TcpTransport

ai = DroneAI(SystemConfig(), transport=TcpTransport("ground-station.local", 5600))
ai.set_patrol_area(north_min=0, north_max=200, east_min=0, east_max=150)  # metres from take-off
# or: ai.set_patrol_perimeter([(0, 0), (0, 150), (200, 150), (200, 0)])

while True:
    frame = SensorFrame(t, forward_v, lateral_v, vertical_v, yaw_rate, image=img,
                        gps=fix, altitude_agl=alt, heading=compass, battery_fraction=batt)
    out = ai.step(frame, latest_operator_command)   # None if nothing new arrived
    flight_controller.send_velocity(out.setpoint)   # forward, right, up [m/s], yaw_rate [rad/s]
```

## Interfaces

**Inputs** (`SensorFrame`): forward / lateral (right +) / vertical (up +) velocity in m/s,
yaw rate in rad/s (clockwise +), camera image; optional extras listed below.

**Operator** (`OperatorCommand`): `forward`, `right`, `up` in [-1, 1] and `mode`
(`1` = command direction, `0` = self fly). Sticks have a deadband and expo, scaled to the
speed limits in `config.py`.

**Outputs**
| packet | rate | content |
|---|---|---|
| telemetry | 10 Hz | accelerometer (m/s², FRD), gyroscope (rad/s, FRD), position N/E/alt + lat/lon, heading, 1-σ uncertainty of each, bias-corrected velocity, mode, battery, alerts |
| image | when needed for 60 % forward overlap, at least every 5 s | JPEG + the same nav/IMU snapshot, 4 ground corners of the photo (local m and lat/lon), detections with ground coordinates |
| setpoint | every step | velocity command for the flight controller |

Wire format and a decoder for the ground station are in `drone_ai/telemetry.py`.

**About "accelerometer and gyroscope readings to establish location":** the drone also
sends its **finished position estimate**. Raw IMU data on its own is a poor location
source: double-integrating accelerometer noise drifts by tens to hundreds of metres within
a minute. Integrating the reported velocities, with corrections from GPS, compass and
camera, drifts far less (see results below). Accel/gyro are still sent for logging and
for any other processing on the ground.

## Additional data required

| Data | Why | Without it |
|---|---|---|
| **Flight controller that accepts velocity setpoints** (PX4 / ArduPilot offboard mode, via MAVLink) | This software sends velocity commands; attitude/motor control stays on the flight controller | Required |
| **Altitude**: rangefinder (lidar) or barometer | Scale for photo footprint, georeferencing, visual odometry; altitude limits; landing | Vertical velocity integration only, drifts. *Strongly recommended* |
| **GPS / GNSS** | Absolute location (lat/lon) and keeps drift bounded | Position is relative to take-off and drifts about 1–2 % of distance flown |
| **Magnetometer (compass) heading** | Absolute heading. Without it, yaw-rate bias rotates the whole track | Heading drifts; GPS can still correct it while moving |
| **Real IMU (accelerometer + gyroscope)** | You want these readings as output. Today they can only be *computed* from velocities, assuming level flight, with no roll/pitch information | Synthetic readings are sent, marked `imu_source: "synthetic"` |
| **Battery state** | Return home / land before the battery runs out | No battery protection |
| **Camera intrinsics + mount**: field of view, resolution, nadir (pointing down) mount, image top = nose | Footprint, georeferencing, visual odometry | Defaults: 70° HFOV, 320×240 |
| **Timestamps** on every sensor sample | Fusion of sensors arriving at different rates | Required |
| **Operator yaw command** (optional) | Yaw rate turns the camera, but the operator cannot command it. Added as optional `OperatorCommand.yaw` | Heading only changes in self-fly mode |
| **Gimbal angles** (if the camera is not fixed straight down) | Correct footprint for tilted images | Assumes nadir |
| **Patrol area / geofence** coordinates | Where to patrol and where never to fly | Patrols nothing; no fence |

## Self-fly behaviour and safety (priority order)

1. Battery ≤ 10 % → **LAND** (cannot be overridden)
2. No operator command for 1.5 s → **HOVER** for 5 s, then **RETURN_HOME** (climb to 40 m, fly home, land). If position is also unknown → **LAND**.
3. Outside the geofence → **GEOFENCE_RETURN**. In manual mode, motion that would cross the fence within 2 s is braked.
4. Battery ≤ 25 % → **RETURN_HOME** (operator can still take manual control)
5. Mode 1 → **MANUAL**; mode 0 → **PATROL** (refused, so the drone hovers, if position σ > 30 m)

The patrol planner generates a lawnmower route whose lane spacing comes from the camera
footprint, so the whole area is photographed. It can also follow a perimeter.

## Simulation results (`python -m sim.run_demo`)

Simulated sensor errors: 3 % velocity scale error, 0.08 m/s velocity bias, 0.3 °/s gyro bias,
1.5 m GPS noise.

| Scenario | Mean / max position error |
|---|---|
| Patrol with GPS | 0.7 m / 1.5 m. Detected objects georeferenced to about 1.2–1.4 m |
| GPS lost for 260 s; velocity bias changes mid-flight; visual odometry **on** | 1.8 m / 4.5 m |
| Same, visual odometry **off** | 3.2 m / 8.7 m |
| Manual → link lost | hover → return home → landed 1.9 m from the take-off point |

## Fruit-fly-brain controller (`flybrain/`, `unity/`)

An alternative self-fly pilot built from the parts of a *Drosophila* brain the job needs:
the **real optic-lobe connectome** (motion vision, 42 of 65 cell types), lobula plate
(self-motion), central complex (compass, path integration, goal steering), mushroom body
(learns the patrol area and flags new things) and descending neurons (the flight policy).
It has ~3.8k trainable parameters and is trained in stages: synthetic optic flow →
simulator/Unity images → imitation of the classical controller → PPO in Unity. It plugs in as
`DroneAI(pilot=FlyBrainPilot(ckpt), detector=MushroomBodyNoveltyDetector())`. The safety
supervisor above stays in charge.

Every stage except the synthetic one runs either in the Python simulator (`--env pysim`,
default) or in the **Unity scene** `Unity/Musca_BHL2026` (`--env unity`): a 3-D city street
with buildings, crashed cars and people. Unity renders the cameras and detects collisions
over a plain TCP bridge (`flybrain/unity_bridge.py` ↔ `DroneTrainingBridge.cs`, no ML-Agents);
dynamics, rewards and the expert stay in Python, so both backends train the same task. In
Unity every episode starts on the ground at one launch pad: the drones learn to take off and
to avoid the buildings, the ground and each other.

Design, rationale and results: **[docs/FLYBRAIN.md](docs/FLYBRAIN.md)**. Unity setup and
training: **[unity/README.md](unity/README.md)**.

```bash
pip install torch
python -m flybrain.train report                      # sizes
python -m flybrain.train vision-synthetic --iters 400
python -m flybrain.train vision  --init checkpoints/vision_synthetic.pt
python -m flybrain.train imitate --init checkpoints/vision.pt
python -m flybrain.train ppo     --init checkpoints/imitate.pt
python -m flybrain.train evaluate --init checkpoints/ppo.pt   # vs. the classical controller

# the same stages in the Unity scene: press Play in the Editor when asked
python -m flybrain.train vision  --env unity --init checkpoints/vision_synthetic.pt
python -m flybrain.train imitate --env unity --init checkpoints/vision.pt     # learns take-off
python -m flybrain.train ppo     --env unity --init checkpoints/imitate.pt --obstacles 15
python -m flybrain.train watch   --env unity --init checkpoints/ppo.pt   # watch it fly
```

## Obstacle arena benchmark (`arena/`, `unity/DroneArena/`)

Plug-and-play comparison for the hackathon: procedural obstacle maps in Unity, the classical
controller vs the fly brain (imitation, then PPO) vs a plain-RL MLP, scored on an unseen map.
Copy `unity/DroneArena/` into a Unity 6 project's `Assets/`, press Play, then run
`python -m arena.run` (or `python -m arena.run --env mock` without Unity).
Details: **[arena/README.md](arena/README.md)**.

## 2D show-off arena (`arena2d/`)

Top-down 2D arena, no Unity: pilots trained from scratch, flights recorded while they learn,
replayed in an interactive page (`replay.html`) and MP4 videos. `python -m arena2d.run --teacher`.
Details: **[arena2d/README.md](arena2d/README.md)**.

## Layout

```
drone_ai/
  system.py     DroneAI main loop
  estimator.py  EKF (position, heading, velocity-sensor bias)
  vision.py     camera model, visual odometry (phase correlation), capture scheduler, detector hook
  control.py    safety supervisor, manual / waypoint / hold controllers, limits
  planner.py    lawnmower and perimeter routes
  imu.py        accel/gyro output (pass-through or synthesised)
  telemetry.py  packet format, file / TCP transports, decoder
  geo.py        frames, lat/lon <-> local metres, geofence test
sim/            kinematic drone + camera simulator, demo scenarios,
                unity_mock.py: Python stand-in for the Unity side (tests, dry runs)
flybrain/
  connectome/   Drosophila optic-lobe connectome (from flyvis, MIT licence)
  optic_lobe.py connectome-constrained network, pruning, initialisation
  regions.py    lobula plate, central complex, mushroom body
  brain.py      FlyBrain = eye -> optic lobe -> lobula plate + central complex -> descending neurons
  stimuli.py    synthetic optic-flow stimuli
  envs.py       training environments (Python simulator / Unity scene)
  unity_bridge.py  TCP bridge to Unity: wire format, launching a build
  train.py      staged training (vision-synthetic, vision, imitate, ppo, evaluate)
  pilot.py      DroneAI integration + mushroom-body novelty detector
unity/          guide to training in the Unity project (../../Unity/Musca_BHL2026,
                Assets/Scripts/DroneTraining/DroneTrainingBridge.cs)
docs/FLYBRAIN.md
tests/
```

## Plugging in a real detector

`vision.ChangeDetector` is only a toy (it flags bright blobs). Implement
`detect(image) -> list[Detection]` with a trained model (e.g. a YOLO-class network
exported to ONNX/TensorRT for people / vehicles / fire) and pass it as
`DroneAI(detector=...)`. Detections are georeferenced automatically.

## Limits of this version

* Assumes flat ground and a level, downward-pointing camera when georeferencing
  (error grows with terrain relief and tilt; feed gimbal/attitude and a terrain model to fix).
* Visual odometry handles translation only. It skips frames with more than 4° of rotation.
* lat/lon conversion is a flat-earth approximation, good within about 10 km of take-off.
* The simulator is kinematic (no aerodynamics). Validate in SITL (PX4/ArduPilot + Gazebo) before flight.
