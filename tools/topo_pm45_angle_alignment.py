#!/usr/bin/env python3
"""PM45: learned local direction features guide spatial correspondence."""
from __future__ import annotations

import hashlib
import csv
import json
import math
import sys
from pathlib import Path

import torch
import torch.nn as nn
import torch.nn.functional as F
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
R8 = ROOT / "build/topo_vector_calibration_round8"
P4 = ROOT / "build/topo_research/p4"
OUT = R8 / "pm45_angle_alignment"
for directory in (P4, R8, ROOT / "tools"):
    sys.path.insert(0, str(directory))

from fusion32 import BQ32Polar
from p4_models import AttentivePool
from p4_eval import metric_block
from p4_train import bq_image
from topo_pm45_aspect_preserved import p4_data32, pm45, resize32_aspect
from topo_pm45_local_steerable import LocalSteerableBranch, unused_polar_grids

ORIENTATIONS = 8
GRID = 8
CHANNELS = 64
ANGLE_TEMPERATURE = 10.0
CONTENT_SCALE = 4.0
POSITION_SIGMA = 0.35
LAST_ANGLE_RECORDS = []


def spatial_log_prior():
    """Return [angle, template-position, input-position] geometric log prior.

    Angles are counterclockwise image rotations in torch.rot90 convention;
    coordinate y grows downward. Undo each hypothesis on input positions.
    """
    centers = (torch.arange(GRID, dtype=torch.float32) + 0.5) * 2 / GRID - 1
    y, x = torch.meshgrid(centers, centers, indexing="ij")
    positions = torch.stack((x.reshape(-1), y.reshape(-1)), dim=-1)
    priors = []
    for k in range(ORIENTATIONS):
        theta = k * 2 * math.pi / ORIENTATIONS
        c, s = math.cos(theta), math.sin(theta)
        # Inverse visual rotation: [x',y'] = [c*x-s*y, s*x+c*y].
        rotated = torch.stack((c*positions[:, 0] - s*positions[:, 1],
                               s*positions[:, 0] + c*positions[:, 1]), dim=-1)
        distance2 = (positions[:, None, :] - rotated[None, :, :]).square().sum(dim=-1)
        priors.append(-distance2 / (2 * POSITION_SIGMA**2))
    return torch.stack(priors)


class AngleAlignedBQ(nn.Module):
    """BQ global context + angle-aligned steerable-local comparisons, no gate."""

    def __init__(self):
        super().__init__()
        # Retain BQ construction order/initialization from PM45, but discard
        # its POLAR branch, cross-adapter and unused original relation head.
        base = BQ32Polar()
        self.bq = base.bq
        self.bq.relation = nn.Identity()
        self.bq.acceptance = nn.Identity()
        self.local = LocalSteerableBranch()
        self.content_projection = nn.Linear(CHANNELS, 32, bias=False)
        self.local_pool = AttentivePool(CHANNELS)
        # Per BQ scale: q pool, t pool, q-attention-entropy product => 960.
        # Aligned local difference + product => 128. No positional gate.
        self.relation = nn.Sequential(nn.Linear(1088, 256), nn.SiLU(inplace=True),
                                      nn.Dropout(0.1), nn.Linear(256, 1))
        self.register_buffer("position_log_prior", spatial_log_prior())

    def encode_image(self, frame):
        return self.bq.encode(frame, None), self.local.feature_map(frame)

    def angle_logits(self, query_local, template_local):
        """Cosine correlation of local orientation histograms, no angle labels."""
        # [1, 8 filters, 8 orientations] and [N, 8 filters, 8 orientations].
        q = query_local.mean(dim=(-2, -1))
        t = template_local.mean(dim=(-2, -1))
        q = q - q.mean(dim=-1, keepdim=True)
        t = t - t.mean(dim=-1, keepdim=True)
        q = F.normalize(q.flatten(1), dim=1, eps=1e-8).view(1, 8, 8)
        t = F.normalize(t.flatten(1), dim=1, eps=1e-8).view(-1, 8, 8)
        # For a +90° torch.rot90 image, the branch's orientation channel is
        # shifted -2; rolling the query by +2 maps it back to the template.
        shifted_q = torch.stack([torch.roll(q[0], shifts=k, dims=1)
                                 for k in range(ORIENTATIONS)], dim=0)
        return torch.einsum("nco,kco->nk", t, shifted_q) * ANGLE_TEMPERATURE

    def bq_context(self, query_maps, template_maps):
        """Retain main-branch global features without same-index q/t products."""
        count = template_maps[0].shape[0]
        values = []
        for level, (q_map, t_map) in enumerate(zip(query_maps, template_maps)):
            q = q_map.expand(count, -1, -1, -1).flatten(2).transpose(1, 2)
            t = t_map.flatten(2).transpose(1, 2)
            q_att = self.bq.cross[level](q, t)
            t_att = self.bq.cross[level](t, q)
            pooled_q = self.bq.pools[level](q_att)
            pooled_t = self.bq.pools[level](t_att)
            entropy = self.bq.cross[level].entropy(q, t)
            values.extend((pooled_q, pooled_t, pooled_q * entropy[:, None]))
        return torch.cat(values, dim=1)

    def aligned_local_features(self, query_local, template_local):
        """Per angle: soft-match input locations into template coordinates."""
        count = template_local.shape[0]
        # [K, input positions, 8 filters * 8 orientations].
        oriented_q = torch.stack([torch.roll(query_local[0], shifts=k, dims=1)
                                   for k in range(ORIENTATIONS)], dim=0)
        q = oriented_q.permute(0, 3, 4, 1, 2).reshape(ORIENTATIONS, GRID*GRID, CHANNELS)
        t = template_local.permute(0, 3, 4, 1, 2).reshape(count, GRID*GRID, CHANNELS)
        q_keys = F.normalize(self.content_projection(q).float(), dim=-1, eps=1e-8)
        t_queries = F.normalize(self.content_projection(t).float(), dim=-1, eps=1e-8)
        # [N, K, template positions, input positions].
        similarity = torch.einsum("ntd,kid->nkti", t_queries, q_keys)
        weights = torch.softmax(similarity * CONTENT_SCALE + self.position_log_prior[None], dim=-1)
        aligned = torch.einsum("nkti,kid->nktd", weights, q.float())
        target = t.float()[:, None, :, :]
        diff = (aligned - target).abs().reshape(-1, GRID*GRID, CHANNELS)
        product = (aligned * target).reshape(-1, GRID*GRID, CHANNELS)
        pooled_diff = self.local_pool(diff).view(count, ORIENTATIONS, CHANNELS)
        pooled_product = self.local_pool(product).view(count, ORIENTATIONS, CHANNELS)
        return torch.cat((pooled_diff, pooled_product), dim=-1)

    def score_encoded(self, query_encoded, template_encoded, return_components=False):
        query_maps, query_local = query_encoded
        template_maps, template_local = template_encoded
        count = template_local.shape[0]
        angles = self.angle_logits(query_local, template_local)
        context = self.bq_context(query_maps, template_maps)
        local = self.aligned_local_features(query_local, template_local)
        features = torch.cat((context[:, None, :].expand(count, ORIENTATIONS, -1), local), dim=-1)
        per_angle = self.relation(features).squeeze(-1)
        # Mixture over angle hypotheses; no averaging of different aligned maps.
        scores = torch.logsumexp(F.log_softmax(angles.float(), dim=1) + per_angle.float(), dim=1)
        if return_components:
            return scores, angles, per_angle
        return scores

    def forward(self, q_frame, t_frames, _q_unused, _t_unused):
        return self.score_encoded(self.encode_image(q_frame), self.encode_image(t_frames))


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest().upper()


def eval_with_angle_records(model, cases, _case_grids, support, _support_grids, device):
    """Same metrics; additionally record true-pair angle posteriors for analysis.

    Recorded metadata never enters inference or checkpoint selection.
    Template features are cached once; no model parameters change in eval.
    """
    global LAST_ANGLE_RECORDS
    model.eval()
    template_index = {t.structure: index for index, t in enumerate(support)}
    frames = torch.cat([bq_image(t.frame, device, binary=False, size=32) for t in support])
    scores, records = [], []
    with torch.no_grad():
        template_encoded = model.encode_image(frames)
        for item in cases:
            q = bq_image(item.frame, device, binary=False, size=32)
            values, angles, _ = model.score_encoded(model.encode_image(q), template_encoded,
                                                     return_components=True)
            if not torch.isfinite(values).all() or not torch.isfinite(angles).all():
                raise ValueError(f"Non-finite evaluation output: {item.path}")
            row = values.cpu().numpy()
            probabilities = torch.softmax(angles[template_index[item.structure]].float(), dim=0).cpu().numpy()
            order = np.argsort(-row)
            rank = int(np.flatnonzero(order == template_index[item.structure])[0]) + 1
            records.append({"path": str(item.path.relative_to(ROOT)),
                            "structure": item.structure, "resolution": int(item.resolution),
                            "rotation": float(item.rotation), "correct_template_rank": rank,
                            "angle_argmax_bin": int(np.argmax(probabilities)),
                            **{f"angle_p{k}": float(probabilities[k]) for k in range(ORIENTATIONS)}})
            scores.append(row)
    LAST_ANGLE_RECORDS = records
    return metric_block(np.stack(scores), cases, support)


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    model_path = OUT / "BQ32_ANGLE_ALIGNMENT.pt"
    metrics_path = OUT / "METRICS_ANGLE_ALIGNMENT.json"
    # The reused training loop initially writes legacy names in our isolated
    # directory. Never overwrite them or any finished output.
    legacy_model = OUT / "BQ32_S1_POLAR_PM45.pt"
    legacy_metrics = OUT / "METRICS_BQ32_S1_POLAR_PM45.json"
    if any(p.exists() for p in (model_path, metrics_path, legacy_model, legacy_metrics)):
        raise FileExistsError("Refusing to overwrite experiment artifacts")
    p4_data32.resize32 = resize32_aspect
    if pm45.load_pretrain32.__globals__["resize32"] is not resize32_aspect:
        raise RuntimeError("PM45 loader is not using the selected aspect adapter")
    pm45.BQ32Polar = AngleAlignedBQ
    pm45.make_grids_rt = unused_polar_grids
    pm45.eval_model = eval_with_angle_records
    pm45.R8 = OUT
    status = pm45.main()
    if status != 0:
        return status
    payload = torch.load(legacy_model, map_location="cpu", weights_only=False)
    payload["result"].update({"work_item": "angle_alignment",
        "model": "BQ32_C8_ANGLE_ALIGNMENT",
        "architecture": "BQ global context + C8 angle-guided local soft correspondence",
        "preprocessing": "foreground crop, isotropic fit to 32, binary threshold, center pad",
        "polar_branch": False, "angle_hypotheses": 8})
    torch.save(payload, model_path)
    metrics = json.loads(legacy_metrics.read_text(encoding="utf-8"))
    metrics.update(payload["result"])
    metrics.update({"checkpoint": str(model_path), "checkpoint_sha256": digest(model_path),
        "script_sha256": digest(Path(__file__)),
        "reference_script_sha256": digest(R8 / "train_bq32_polar_pm45.py"),
        "aspect_baseline_sha256": digest(R8 / "pm45_aspect_preserved/BQ32_S1_POLAR_PM45.pt"),
        "manifest_sha256": digest(pm45.CORPUS / "manifest.tsv"),
        "split_sha256": digest(pm45.CORPUS / "split.json"),
        "uses_nominal_rotation_preprocessing": True, "pretraining_only": True})
    metrics_path.write_text(json.dumps(metrics, indent=2)+"\n", encoding="utf-8")
    # Full validation is the last PM45 evaluation. These are observational
    # true-template posteriors, not inference-time access to the true label.
    if len(LAST_ANGLE_RECORDS) != 2880:
        raise RuntimeError(f"Expected 2880 full-val angle records, got {len(LAST_ANGLE_RECORDS)}")
    with (OUT / "ANGLE_OBSERVATIONS.csv").open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(LAST_ANGLE_RECORDS[0]))
        writer.writeheader()
        writer.writerows(LAST_ANGLE_RECORDS)
    # Legacy names are kept as recoverable raw artifacts, not overwritten.
    print("ANGLE_ALIGNMENT_RUN_FINALIZED", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
