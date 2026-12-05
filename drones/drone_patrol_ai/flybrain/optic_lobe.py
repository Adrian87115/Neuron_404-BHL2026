"""Connectome-constrained optic lobe (lamina + medulla + lobula/lobula plate inputs).

Built from the Drosophila optic-lobe connectome used by flyvis
(Lappalainen et al., Nature 2024; data from FIB-25/FIB-19 EM reconstructions).

What is FIXED by the connectome (not trained):
    which cell types exist, which connect, the sign of each connection
    (excitatory / inhibitory), the spatial offsets between columns and the
    synapse counts.
What is TRAINED (a few hundred numbers):
    per cell type: resting potential (bias) and membrane time constant;
    per connected cell-type pair: one synaptic strength scale (non-negative).
    (Weights are shared across columns, so the parameter count does not depend on
    the lattice size.)

Dynamics (passive point neurons, graded synapses, as in flyvis):
    tau_i dV_i/dt = -V_i + b_i + sum_j sign_ij * N_ij * s_type(ij) * relu(V_j) + input_i

Pruning keeps only cell types that matter for the drone: types that supply at
least ``min_input_fraction`` of the synaptic input of an already-kept type,
starting from the motion detectors T4a-d / T5a-d. Colour/polarisation
photoreceptors R7/R8 are dropped (greyscale camera).
"""
from __future__ import annotations

import json
import os
from collections import defaultdict
from dataclasses import dataclass

import numpy as np
import torch
import torch.nn as nn

from .hexlattice import hex_coords

DEFAULT_CONNECTOME = os.path.join(os.path.dirname(__file__), "connectome", "fib25-fib19_v2.2.json")
MOTION_TYPES = ["T4a", "T4b", "T4c", "T4d", "T5a", "T5b", "T5c", "T5d"]
RECTIFIED_TYPES = {t: 0.0 for t in MOTION_TYPES}
# Membrane time-constant priors (s) from fly physiology: fast vs slow input arms of
# the ON (T4) and OFF (T5) motion detectors (Behnia et al. 2014; Arenz et al. 2017;
# Strother et al. 2017). All other types start at the default. All are trained.
TIME_CONSTANT_PRIORS = {
    "Mi1": 0.02, "Tm3": 0.02, "Tm1": 0.02, "Tm2": 0.02, "Tm4": 0.02,
    "Mi4": 0.12, "Mi9": 0.12, "Tm9": 0.12,
}
PHOTORECEPTORS = ["R1", "R2", "R3", "R4", "R5", "R6", "R7", "R8"]


@dataclass
class PrunedConnectome:
    cell_types: list[str]
    strides: dict[str, tuple[int, int]]
    edges: list[dict]  # src, tar, sign, offsets [((du, dv), n_syn)]
    inputs: list[str]
    outputs: list[str]


def load_connectome(path: str = DEFAULT_CONNECTOME, targets: list[str] | None = None,
                    min_input_fraction: float = 0.10,
                    exclude: tuple[str, ...] = ("R7", "R8")) -> PrunedConnectome:
    with open(path) as f:
        d = json.load(f)
    targets = targets or MOTION_TYPES
    total_in: dict[str, dict[str, float]] = defaultdict(dict)
    for e in d["edges"]:
        total_in[e["tar"]][e["src"]] = sum(o[1] for o in e["offsets"])

    keep = set(targets)
    frontier = list(targets)
    while frontier:
        t = frontier.pop()
        tot = sum(total_in[t].values()) or 1.0
        for s, n in total_in[t].items():
            if s not in keep and s not in exclude and n / tot >= min_input_fraction:
                keep.add(s)
                frontier.append(s)

    order = [n["name"] for n in d["nodes"] if n["name"] in keep]
    strides = {n["name"]: tuple(n["pattern"][1]) for n in d["nodes"] if n["name"] in keep}
    edges = [
        {"src": e["src"], "tar": e["tar"], "sign": float(e["alpha"]),
         "offsets": [(tuple(o[0]), float(o[1])) for o in e["offsets"]]}
        for e in d["edges"] if e["src"] in keep and e["tar"] in keep
    ]
    return PrunedConnectome(order, strides, edges,
                            inputs=[t for t in order if t in PHOTORECEPTORS],
                            outputs=list(targets))


class OpticLobe(nn.Module):
    def __init__(self, connectome: PrunedConnectome | None = None, extent: int = 8,
                 dt: float = 0.02, init_time_const: float = 0.05, init_bias: float = 0.5,
                 input_gain: float = 1.0, seed: int = 0):
        super().__init__()
        self.c = connectome or load_connectome()
        self.extent, self.dt = extent, dt
        u_all, v_all = hex_coords(extent)
        self.n_columns = len(u_all)

        # ---- neurons: one per cell type per (strided) column
        node_type, node_u, node_v = [], [], []
        index: dict[tuple[str, int, int], int] = {}
        for ti, t in enumerate(self.c.cell_types):
            su, sv = self.c.strides[t]
            for u, v in zip(u_all, v_all):
                if u % su == 0 and v % sv == 0:
                    index[(t, int(u), int(v))] = len(node_type)
                    node_type.append(ti)
                    node_u.append(u)
                    node_v.append(v)
        self.n_neurons = len(node_type)
        self.register_buffer("node_type", torch.tensor(node_type))
        type_idx = {t: i for i, t in enumerate(self.c.cell_types)}

        # column index of each neuron of full-lattice types (for reading outputs/inputs)
        col_of = {(int(u), int(v)): i for i, (u, v) in enumerate(zip(u_all, v_all))}
        self._type_cols: dict[str, torch.Tensor] = {}
        for t in self.c.cell_types:
            if self.c.strides[t] == (1, 1):
                ids = [index[(t, int(u), int(v))] for u, v in zip(u_all, v_all)]
                self.register_buffer(f"_idx_{_safe(t)}", torch.tensor(ids))
        self._col_of = col_of

        # ---- synapses: convolutional (same offsets in every column)
        by_type: dict[str, list[tuple[int, int, int]]] = defaultdict(list)
        for (t, u, v), i in index.items():
            by_type[t].append((u, v, i))
        src, tar, sign, nsyn, etype = [], [], [], [], []
        for ei, e in enumerate(self.c.edges):
            for (du, dv), n in e["offsets"]:
                for u, v, si in by_type[e["src"]]:
                    ti = index.get((e["tar"], u + du, v + dv))
                    if ti is not None:
                        src.append(si)
                        tar.append(ti)
                        sign.append(e["sign"])
                        nsyn.append(n)
                        etype.append(ei)
        self.n_synapses = len(src)
        self.register_buffer("syn_index", torch.tensor([tar, src]))
        self.register_buffer("syn_fixed", torch.tensor(np.array(sign) * np.array(nsyn), dtype=torch.float32))
        self.register_buffer("syn_type", torch.tensor(etype))

        # ---- trainable parameters (shared per cell type / per connection type)
        g = torch.Generator().manual_seed(seed)
        n_types = len(self.c.cell_types)
        self.bias = nn.Parameter(init_bias + 0.05 * torch.randn(n_types, generator=g))
        # time constants: physiological priors (fast vs slow motion-detector input
        # arms) with a small random spread; training tunes them per cell type.
        spread = torch.empty(n_types).uniform_(np.log(0.6), np.log(1.6), generator=g)
        tau0 = torch.tensor([TIME_CONSTANT_PRIORS.get(t, init_time_const) for t in self.c.cell_types])
        self.log_tau = nn.Parameter(torch.log(tau0) + spread)
        # syn_strength = softplus(raw) >= 0. Initialised so that every neuron's
        # total absolute input weight is ~input_gain (relative weights and signs
        # still come from the connectome). flyvis' default (0.01 / <N>) attenuates
        # the signal ~100x per synaptic layer, which leaves T4/T5 unresponsive
        # until after very long training.
        total_in: dict[str, float] = defaultdict(float)
        for e in self.c.edges:
            total_in[e["tar"]] += sum(n for _, n in e["offsets"])
        s0 = torch.tensor([input_gain / total_in[e["tar"]] for e in self.c.edges], dtype=torch.float32)
        self.raw_strength = nn.Parameter(torch.log(torch.expm1(s0)))

        in_neurons = torch.cat([self.type_indices(t) for t in self.c.inputs])
        in_cols = torch.arange(self.n_columns).repeat(len(self.c.inputs))
        self.register_buffer("in_neurons", in_neurons)
        self.register_buffer("in_cols", in_cols)

    # ------------------------------------------------------------------ utils
    def type_indices(self, cell_type: str) -> torch.Tensor:
        return getattr(self, f"_idx_{_safe(cell_type)}")

    def n_parameters(self) -> int:
        return sum(p.numel() for p in self.parameters())

    def weight_matrix(self) -> torch.Tensor:
        strength = torch.nn.functional.softplus(self.raw_strength)
        values = self.syn_fixed * strength[self.syn_type]
        return torch.sparse_coo_tensor(self.syn_index, values, (self.n_neurons, self.n_neurons),
                                       check_invariants=False).coalesce()

    def initial_state(self, batch: int) -> torch.Tensor:
        return self.bias[self.node_type].unsqueeze(0).expand(batch, -1).clone()

    @torch.no_grad()
    def calibrate_resting_potentials(self, operating_point: float = 0.5, rounds: int = 30,
                                     settle_steps: int = 60, grey: float = 0.5,
                                     special: dict[str, float] | None = None) -> None:
        """Set each cell type's bias so it rests at its operating point under uniform grey.

        * Graded interneurons rest at ``operating_point`` (0.5): with rectified
          synapses a cell type resting below zero transmits nothing and cuts
          everything downstream off from the eye.
        * T4/T5 rest at threshold (``RECTIFIED_TYPES``): their output is half-wave
          rectified, as measured in the fly. Without this nonlinearity they act as
          linear filters, whose responses to a textured scene cancel when pooled
          by the lobula plate, so no direction signal survives.
        No data is used; training adjusts the biases afterwards.
        """
        targets = {t: operating_point for t in self.c.cell_types}
        targets.update(RECTIFIED_TYPES if special is None else special)
        target = torch.tensor([targets[t] for t in self.c.cell_types])
        x = torch.full((1, self.n_columns), grey)
        n_types = len(self.c.cell_types)
        for _ in range(rounds):
            W = self.weight_matrix()
            V = self.initial_state(1)
            for _ in range(settle_steps):
                V = self.step(V, x, W)
            mean_v = torch.zeros(n_types).index_add_(0, self.node_type, V[0])
            mean_v /= torch.bincount(self.node_type, minlength=n_types).float()
            self.bias += 0.8 * (target - mean_v)

    # --------------------------------------------------------------- dynamics
    def step(self, V: torch.Tensor, photoreceptor: torch.Tensor, W: torch.Tensor | None = None
             ) -> torch.Tensor:
        """One Euler step. V: (B, n_neurons); photoreceptor: (B, n_columns) luminance."""
        W = W if W is not None else self.weight_matrix()
        tau = torch.clamp(torch.exp(self.log_tau), min=self.dt)[self.node_type]
        drive = torch.zeros_like(V)
        drive[:, self.in_neurons] = photoreceptor[:, self.in_cols]
        syn = torch.sparse.mm(W, torch.relu(V).T).T
        dV = (-V + self.bias[self.node_type] + syn + drive) / tau
        return V + self.dt * dV

    def read(self, V: torch.Tensor, types: list[str] | None = None) -> torch.Tensor:
        """Activity (relu) of the given full-lattice types -> (B, n_types, n_columns)."""
        types = types or self.c.outputs
        return torch.stack([torch.relu(V[:, self.type_indices(t)]) for t in types], dim=1)


def _safe(name: str) -> str:
    return name.replace("(", "_").replace(")", "_")
