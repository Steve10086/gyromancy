#!/usr/bin/env python3
"""PM45 pretraining-only ablations of the independently cacheable polar token.

The training/data/evaluation protocol is the existing WI-54 PM45 script.  No
game path, corpus, baseline checkpoint, or fine-tuning data is modified.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
import time
from pathlib import Path

import numpy as np
import torch
import torch.nn as nn
import torch.nn.functional as F

ROOT = Path(__file__).resolve().parents[1]
P4 = ROOT / "build/topo_research/p4"
R8 = ROOT / "build/topo_vector_calibration_round8"
OUT = R8 / "polar_token_ablation"
for directory in (P4, R8, ROOT / "tools"):
    sys.path.insert(0, str(directory))

from fusion32 import BQ32Polar, ReducedPolar, make_grids_rt
from p4_common import seed_everything
from p4_data import sample_train_batch
from p4_data32 import load_pretrain32
from p4_eval import metric_block
from p4_train import BQ_CLIP, BQ_LR, BQ_WARMUP, bq_image, lr_at, match_loss

CORPUS = ROOT / "build/topo_synthetic_vector_expanded_cavity32_raster"
SEED = 4401
EVAL_EVERY = 50
PATIENCE = 10


class TokenAblation(ReducedPolar):
    """Keep the original encoder and token interface; change only pooling."""

    def __init__(self, original: ReducedPolar, variant: str):
        super().__init__()
        self.load_state_dict(original.state_dict())
        self.variant = variant
        if variant == "radial":
            # Share the baseline first projection across rings, then mix their
            # representations before the unchanged 128 -> 64 token projection.
            self.ring_mix = nn.Linear(3 * 128, 128)
        elif variant == "phase":
            # 8 grouped channels x 3 ring pairs x 8 frequencies x (real, imag).
            self.phase_projection = nn.Linear(8 * 3 * 8 * 2, 128, bias=False)
        else:
            raise ValueError(variant)

    def feature_map(self, polar):
        def circ(module, value):
            value = torch.cat([value[..., -1:], value, value[..., :1]], dim=-1)
            return module(F.pad(value, (0, 0, 1, 1), mode="constant", value=0.0))

        x = F.silu(self.norm1(circ(self.conv1, polar)))
        x = F.silu(self.norm2(circ(self.conv2, x)))
        return F.silu(self.norm3(circ(self.conv3, x)))

    def forward(self, polar):
        # FFT in float32, consistent with the baseline on CUDA under autocast.
        x = self.feature_map(polar)
        spectrum = torch.fft.rfft(x.float(), dim=-1)
        rings = torch.tensor_split(spectrum, 3, dim=2)
        if self.variant == "radial":
            magnitudes = [part.abs().mean(dim=2).flatten(1) for part in rings]
            hidden = [self.mlp[0](part) for part in magnitudes]
            hidden = self.ring_mix(torch.cat(hidden, dim=1))
        else:
            baseline = spectrum.abs().mean(dim=2).flatten(1)
            hidden = self.mlp[0](baseline)
            # Project channels by fixed group mean so phase features remain
            # compact. Complex pooling precedes the cross-ring product.
            pooled = [part.mean(dim=2)[:, :, 1:9].reshape(
                x.shape[0], 8, 8, 8).mean(dim=2) for part in rings]
            pairs = []
            for a, b in ((0, 1), (0, 2), (1, 2)):
                cross = pooled[a] * pooled[b].conj()
                # Bounded coherence; epsilon suppresses near-empty features.
                cross = cross / (pooled[a].abs() * pooled[b].abs() + 1e-3)
                pairs.extend((cross.real, cross.imag))
            phase = torch.stack(pairs, dim=2).flatten(1)
            hidden = hidden + self.phase_projection(phase)
        token = self.mlp[1:](hidden)
        return F.normalize(token, dim=1)


def make_model(variant):
    model = BQ32Polar()
    model.polar = TokenAblation(model.polar, variant)
    return model


def evaluate(model, cases, grids, templates, template_grids, device):
    model.eval()
    frames = torch.cat([bq_image(t.frame, device, binary=False, size=32)
                        for t in templates], dim=0)
    polar = torch.from_numpy(np.stack(template_grids)).unsqueeze(1).to(device)
    scores = []
    with torch.no_grad():
        for item in cases:
            query = bq_image(item.frame, device, binary=False, size=32)
            query_polar = torch.from_numpy(grids[str(item.path)])[None, None].to(device)
            scores.append(model(query, frames, query_polar, polar).cpu().numpy())
    return metric_block(np.stack(scores), cases, templates)


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest().upper()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--variant", choices=("radial", "phase"), required=True)
    parser.add_argument("--device", default="cuda" if torch.cuda.is_available() else "cpu")
    parser.add_argument("--max-steps", type=int, default=2000)
    parser.add_argument("--no-amp", action="store_true")
    args = parser.parse_args()
    OUT.mkdir(parents=True, exist_ok=True)
    result_path = OUT / f"metrics_{args.variant}.json"
    checkpoint_path = OUT / f"checkpoint_{args.variant}.pt"
    if result_path.exists() or checkpoint_path.exists():
        raise FileExistsError("Refusing to overwrite an existing experiment")

    device = torch.device(args.device)
    amp = device.type == "cuda" and not args.no_amp
    seed_everything(SEED)
    started = time.time()
    data = load_pretrain32(CORPUS, CORPUS / "split.json", canonicalize_high=True)
    grids, template_grids = make_grids_rt(data["train"] + data["val"], data["templates"])
    model = make_model(args.variant).to(device)
    optimizer = torch.optim.AdamW(model.parameters(), lr=BQ_LR, weight_decay=1e-4)
    scaler = torch.amp.GradScaler("cuda", enabled=amp)
    subset = [item for s in data["val_structures"] for item in data["val_by_structure"][s][:4]]
    support = list(data["val_templates"])
    support_grids = [template_grids[t.structure] for t in support]
    best = best_key = None
    best_step = stale = 0
    history = []
    for step in range(args.max_steps + 1):
        if step % EVAL_EVERY == 0:
            metrics = evaluate(model, subset, grids, support, support_grids, device)
            key = (metrics["top1_count"], metrics["top3_count"], -step)
            history.append({"step": step, "val_top1": key[0], "val_top3": key[1],
                            "val_total": len(subset)})
            print(json.dumps(history[-1]), flush=True)
            if best_key is None or key > best_key:
                best_key, best_step, stale = key, step, 0
                best = {k: v.detach().cpu().clone() for k, v in model.state_dict().items()}
            else:
                stale += 1
                if stale >= PATIENCE and step >= 100:
                    break
        if step == args.max_steps:
            break
        model.train()
        optimizer.zero_grad(set_to_none=True)
        lr = lr_at(step, args.max_steps, BQ_LR, BQ_WARMUP)
        for group in optimizer.param_groups:
            group["lr"] = lr
        queries = sample_train_batch(data, SEED, step)
        for query in queries:
            with torch.autocast(device_type="cuda", dtype=torch.float16, enabled=amp):
                q = bq_image(query.item.frame, device, binary=False, size=32)
                frames = torch.cat([bq_image(t.frame, device, binary=False, size=32)
                                    for t in query.templates], dim=0)
                qp = torch.from_numpy(grids[str(query.item.path)])[None, None].to(device)
                tp = torch.from_numpy(np.stack([template_grids[t.structure]
                                                for t in query.templates])).unsqueeze(1).to(device)
                loss, _, _ = match_loss(model(q, frames, qp, tp))
            scaled = loss / len(queries)
            if scaler.is_enabled():
                scaler.scale(scaled).backward()
            else:
                scaled.backward()
        if scaler.is_enabled():
            scaler.unscale_(optimizer)
            torch.nn.utils.clip_grad_norm_(model.parameters(), BQ_CLIP)
            scaler.step(optimizer)
            scaler.update()
        else:
            torch.nn.utils.clip_grad_norm_(model.parameters(), BQ_CLIP)
            optimizer.step()

    model.load_state_dict(best)
    full = evaluate(model, data["val"], grids, support, support_grids, device)
    result = {"variant": args.variant, "seed": SEED, "best_step": best_step,
              "max_steps": args.max_steps, "val": full, "history": history,
              "runtime_seconds": time.time() - started,
              "params": sum(p.numel() for p in model.parameters()),
              "script_sha256": sha(Path(__file__)),
              "manifest_sha256": sha(CORPUS / "manifest.tsv"),
              "split_sha256": sha(CORPUS / "split.json"),
              "baseline_checkpoint_sha256": sha(R8 / "BQ32_S1_POLAR_PM45.pt"),
              "canonicalize_high_uses_nominal_rotation": True,
              "training": "synthetic pretraining only, from scratch", "amp": amp}
    torch.save({"model": best, "variant": args.variant, "image_size": 32,
                "canonicalize_high": True, "result": result}, checkpoint_path)
    result["checkpoint_sha256"] = sha(checkpoint_path)
    result_path.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(result, indent=2), flush=True)


if __name__ == "__main__":
    main()
