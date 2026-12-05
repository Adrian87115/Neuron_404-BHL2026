# Fruit-fly-brain controller

## What was taken from the fly, and what was left out

A *Drosophila* brain has ~140,000 neurons. A patrol drone needs four of its jobs:
seeing its own motion, keeping a compass heading and a home vector, steering towards a
goal, and noticing something new. Only the circuits for those jobs are kept:

| Fly brain region | Job in the fly | Job in the drone | How it is built | Trainable params |
|---|---|---|---|---|
| **Retina + photoreceptor adaptation** (R1–R6) | light → contrast signal | camera → hexagonal "ommatidia" (127 at radius 6, 721 = full fly eye at radius 15), with brightness adaptation and contrast gain control | fixed | 0 |
| **Optic lobe**: lamina, medulla, motion detectors T4 (ON) / T5 (OFF) | local motion in 4 directions | local image motion over the ground | **real connectome** (flyvis, FIB-25/FIB-19 EM data), pruned from 65 to 42 cell types | **450** |
| **Lobula plate tangential cells** (HS/VS) and looming cells (LPLC2) | wide-field self-motion, looming | ego-motion (forward / sideways / climb / yaw) | structured model: signed pooling of T4/T5 over large fields | 929 + 68 read-out |
| **Central complex**: E-PG ring, P-EN, PFN, hΔ/FC, FC2, PFL2/PFL3 | heading compass, path integration, goal steering | heading from gyro (halteres) + compass; home vector; turn / speed signals towards the waypoint | anatomically structured, from the literature | 3 |
| **Mushroom body**: Kenyon cells, APL, familiarity output neuron (MBON), dopamine | learning familiar views | patrol anomaly detector: learns the area on lap 1, flags new things later | random sparse expansion + local plasticity, no backprop | 0 (learns online) |
| **Descending neurons** | brain → flight motor | brain → velocity command | small network (32 units) | 2,344 |

**Left out**: olfaction (antennal lobe, lateral horn), taste and feeding (SEZ),
hearing (AMMC), courtship and aggression circuits, clock neurons, the leg/wing motor
system in the ventral nerve cord (the flight controller does that job), colour/polarisation
vision (R7/R8, since the camera is greyscale), and lobula columnar object-detection
pathways (a trained detector does better here, see part 1).

**Size**: ~3,800 trainable parameters; 5,300 simulated neurons; 155,000 synapses at
127 columns (8,900 neurons at 217 columns; 29,700 at the full 721-column fly eye). The
parameter count does not grow with eye size, because weights are shared per cell type
across columns as in the fly. That is the main reason the model stays small.

## Pruning rule

Start from the motion detectors T4a–d and T5a–d. Repeatedly add every cell type that
supplies ≥ 10 % of the synaptic input of a type already kept. Drop R7/R8. Result: 42 types
(R1–6, L1–5, Lawf2, Am, C2, C3, CT1, Mi1/4/9/10/13, Tm1/2/3/4/9, TmY…, T2a, T4a–d, T5a–d).
`load_connectome(min_input_fraction=…)` changes the threshold (0.02 keeps 61 types).

## What is fixed and what is learned in the optic lobe

Fixed by the connectome: which cell types connect, the sign (excitatory / inhibitory), the
column offsets, and the synapse counts. Learned (as in flyvis): one resting potential and one
time constant per cell type, and one non-negative strength per connected cell-type pair.

## Making the connectome work from the start (initialisation)

With flyvis's default initialisation the eye was functionally blind: T4/T5 output did not
change at all with the input. Five biologically grounded fixes, each checked:

1. **Signal-preserving synapse strengths.** Each neuron's total input weight starts at about
   1. The connectome still sets the relative weights and signs. (The default 0.01/⟨N⟩
   attenuates the signal about 100× per layer.)
2. **Calibrated resting potentials.** On grey input, graded interneurons rest at 0.5, so
   rectified synapses transmit. Before this, L1/L2 sat below threshold 90 % of the time and
   cut the motion pathways off from the eye.
3. **T4/T5 rest at threshold (half-wave rectified, as measured in flies).** Without this
   nonlinearity they act as linear filters, whose responses to a textured scene cancel when
   pooled, so no direction signal survives.
4. **Time-constant priors from physiology.** Fast input arms (Mi1, Tm3, Tm1, Tm2, Tm4) start
   at 20 ms and slow arms (Mi4, Mi9, Tm9) at 120 ms. A small random spread is added, and
   training tunes them.
5. **Photoreceptor contrast gain control** (compressive). Simulator images have 3× lower
   contrast than the synthetic stimuli. Without gain control, the motion signals were too
   weak to use.

After these fixes, the **untrained** network is already motion-sensitive: a linear
read-out of pooled T4/T5 activity decodes forward / sideways / yaw ego-motion from
simulator images with R² ≈ 0.7 / 0.6 / 0.7 (in-sample). Direction selectivity comes from
the wiring and the physiological priors.

## Training approach: staged, cheapest signal first

End-to-end RL from pixels would need tens of millions of frames. Instead:

| Stage | Method | What trains | Data |
|---|---|---|---|
| 0 `vision-synthetic` | least-squares read-out init, then supervised regression | optic lobe (lr/10), lobula plate, read-out | synthetic textures moving with known ego-motion, rendered directly on the eye lattice: free, decorrelated, perfectly labelled |
| 1 `vision` | least-squares re-fit, then supervised regression | same | simulator / Unity images with ground-truth ego-motion |
| 2 `imitate` | behaviour cloning + DAgger | descending neurons | the classical patrol controller from part 1 as a privileged expert |
| 3 `ppo` | reinforcement learning (PPO, asymmetric critic) | descending neurons | task reward: progress, waypoints, altitude, smoothness, crashes |

Reasons for this order:
* Ego-motion has exact labels in simulation, so supervised learning is orders of magnitude
  cheaper than learning vision through reward.
* Imitation gives a competent flier in minutes. RL then only refines a ~2.4k-parameter policy
  (obstacles, wind, smoothness, things the expert doesn't do) instead of searching from scratch.
* Vision and the central complex are frozen during RL, so PPO runs on stored features with
  a feed-forward policy (no recurrent PPO). Rollouts stay cheap and stable.
* The critic sees privileged simulator state (asymmetric actor-critic). This speeds learning
  and isn't needed at deployment.

## Safety

The learned pilot only flies in PATROL mode. Part 1's safety supervisor still owns
link-loss, battery, geofence, altitude limits and landing, and clamps and slew-limits every
command the brain issues. The fly brain cannot override these safety rules.

## Results in this repository (CPU, minutes; see "Status")

Everything below ran on a 4-core CPU, eye radius 6 (127 columns), 8 parallel simulator
environments. Total training time was about 25 minutes. Read these numbers as evidence
that each stage learns, not as a finished pilot.

**Vision (ego-motion from the camera, R² on held-out data; 1 = perfect, 0 = guessing the mean)**

| | forward | sideways | climb | yaw |
|---|---|---|---|---|
| Untrained connectome + least-squares read-out, simulator images | 0.70 | 0.59 | 0.17 | 0.71 (in-sample) |
| After synthetic pre-training (80 iters, 2 min), synthetic stimuli | 0.62 | 0.61 | 0.0 | 0.38 |
| After simulator fine-tuning (60 iters, 1 min), **held-out simulator flights** | **0.44** | **0.43** | 0.01 | **0.54** |
| (correlation with truth on the same held-out flights) | 0.72 | 0.67 | 0.13 | 0.76 |

Climb rate (image expansion) is not learned yet; the rangefinder supplies it. Yaw also comes
from the gyroscope, so vision adds a second, independent estimate.

**Flight (deterministic evaluation, 8 drones × 30 s, same random scenes for all)**

| Pilot | reward / step | waypoints / min | failures |
|---|---|---|---|
| Classical controller (part 1, privileged expert) | 0.137 | 7.25 | 0 |
| Fly brain after imitation (16 DAgger iters, ~10 min) | 0.032 | 0.75 | 1 |
| Fly brain after + PPO (15 iters, ~5 min) | 0.071 | 2.25 | 1 |

The fly brain flies the patrol on its own, and PPO doubled its reward within minutes. It is
still clearly below the expert. Closing the gap needs longer DAgger (more on-policy
corrections) and much longer PPO, which are normal amounts of compute on a GPU with
Unity running many drones in parallel.

**Inside the full onboard system** (`DroneAI(pilot=FlyBrainPilot("checkpoints/ppo.pt"))`,
90 s patrol, EKF + safety supervisor active): stayed in PATROL the whole time, held
altitude at 29.8–30.2 m with its own climb command, flew 160 m and reached 1 waypoint.
The classical controller reached 9 waypoints in the same scene. The trained brain is a
**22 KB** checkpoint.

**Lessons that made the connectome trainable** (each measured; see "Making the connectome work"):

* Default initialisation: T4/T5 output was constant, so the eye was functionally blind.
* Each initialisation fix made the motion signal readable: R² went from about 0 to 0.78 on
  synthetic stimuli before any training.
* Gradient training of the read-out from a random start ended below a simple least-squares
  read-out. Initialising the lobula plate and read-out **in closed form** (ridge regression
  on a few thousand frames, seconds of compute) and refining with gradients fixed this. It
  is now the default (`lsq_init=True`).

**Mushroom-body novelty detector** (one learning lap, revisits with ±1.5 m path jitter):
novelty roughly doubles at a new vehicle. With the threshold at the 99th percentile of clean
revisits, about 50 % of frames showing the vehicle are flagged, against about 1 % false alarms elsewhere.
Each vehicle appears in about 40 frames, so it is flagged many times.

## Status and next steps

* **Done and tested:** connectome loading and pruning, optic-lobe dynamics, lobula plate,
  central complex (steering sign; path integration within 2 % over 100 m), mushroom body
  (seen vs unseen), synthetic stimuli, Python simulator environment, all four training
  stages, integration as `DroneAI(pilot=…)`, novelty detector.
* **Unity backend:** `UnityPatrolEnv` + `flybrain/unity_bridge.py` (Python) and
  `DroneTrainingBridge.cs` (Unity project `Unity/Musca_BHL2026`). Episodes start on the
  ground at a launch pad found in the scene; collisions with the scene, the ground and other
  drones (closer than 1.2 m) end the episode. Tested against a Python
  mock of the Unity side (`sim/unity_mock.py`, `tests/test_unity_bridge.py`), and the C#
  bridge was compiled and run against the Python trainer with stand-in Unity APIs.
  It has not been run inside the Unity Editor yet: no Unity in this environment.
* **Needs more compute than a CPU session:** the training runs here are minutes long and
  only show that each stage learns. Expect thousands of vision iterations (GPU, extent 8–15)
  and a few million PPO steps in Unity for a deployable policy.
* **Optional warm start:** flyvis publishes optic-flow-trained parameters for this
  connectome (download needs a Google Drive API key). Mapping them onto the pruned types
  would skip most of stage 0.
* Swap the structured central complex and lobula plate for FlyWire / hemibrain
  connectivity (neuPrint) if more anatomical fidelity is wanted. The interfaces stay the same.
