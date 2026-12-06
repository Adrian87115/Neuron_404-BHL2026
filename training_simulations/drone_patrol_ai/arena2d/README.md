# 2D arena: stay alive and cover new ground

A top-down 2D version of the obstacle arena for showing off. **No Unity needed.** Pilots are
trained **from scratch** while their flights are recorded at several points during training.
The result is an interactive replay page and videos showing how each one learned.

```bash
pip install -r requirements.txt matplotlib imageio-ffmpeg
python -m arena2d.run --teacher            # quick: ~3 min training + ~5 min videos
python -m arena2d.run --budget standard    # longer training, better pilots
```

Open **`runs2d/<time>/replay.html`** in any browser. It is one file, works offline, and you can send it to people.

## Pilots
All pilots get their goals from the same frontier planner: the nearest ground they haven't seen.

| Pilot | Senses | Training |
|---|---|---|
| Regular controller | goal | none: flies straight to the goal, no obstacle avoidance |
| Plain RL (MLP) | goal, self-motion, front eye | PPO from scratch, generic 2×64 network (~9k parameters) |
| Fly brain (no front eye) | goal, self-motion | PPO from scratch, fly layout (~400 parameters) |
| Fly brain (front eye) | goal, self-motion, front eye | PPO from scratch, fly layout with looming sectors (~1.2k parameters) |
| Teacher (`--teacher`) | **the map** | none: reference for perfect avoidance |

* **Front eye:** 32 ommatidia over the front 180°, each measuring nearness and looming
  (how fast an obstacle grows). It is a 1D compound eye.
* **Fly brain layout:** the front eye feeds 8 LPLC2-like looming sectors. The goal goes through
  central-complex steering (PFL3 turn, PFL2 drive). Together with self-motion, these drive the
  descending neurons (32 units), which output forward, sideways and turn commands. In 2D the eye
  measures nearness directly, so this keeps the fly's circuit layout rather than the connectome
  optic lobe, which needs camera images (that one is used in the 3D Unity benchmark).
* **Reward:** + new ground seen, + a small bonus for staying alive, + progress towards the goal,
  − crash (flying into a tower or out of the arena).
* **Maps:** the towers of `explore-train` for training and `explore-eval` for recording, an
  unseen layout. Every recording starts from identical positions.

## Output (`runs2d/<time>/`)
| File | What |
|---|---|
| `replay.html` | **Compare pilots** at any training stage, or **Learning progress** for one pilot, with every stage side by side. Play/pause (Space), speed, time slider, trail length. Explored ground fills in green, crashes flash red, live counters per panel. Learning curves at the bottom. |
| `compare.mp4` | all pilots, fully trained |
| `learning_<pilot>.mp4` | one pilot from untrained to fully trained (one per learned pilot) |
| `learning_curves.png` | new ground, crashes and mean life vs training iteration |
| `results.md`, `results.json` | numbers |
| `records.json.gz`, `*.pt` | raw recordings and trained pilots |

Videos are MP4 when ffmpeg is available (`pip install imageio-ffmpeg` provides it), otherwise GIF.
Skip them with `--no-video`; rebuild them later with `python -m arena2d.replay runs2d/<time>`.

Other options: `--iters N`, `--envs N` (parallel training drones), `--eval-steps N` (0.1 s each),
`--n-eval N` (drones per recording), `--snapshots N` (recorded stages), `--pilots regular,fly2`.
