"""Generic synthetic-only rejection-head training for WI-13."""

from __future__ import annotations

import numpy as np
import torch
import torch.nn as nn

from topo_raster_pair_head import PairHead
from topo_raster_rejection import generate_negatives


def train_head(model, train_items, train_structures, train_templates,
               feature_fn, device, mix, seed=23100, corruptions_per_item=2):
    rng = np.random.default_rng(seed)
    structures = sorted(train_structures)
    groups = [structures[index:index + 20]
              for index in range(0, len(structures), 20)]
    positive_matrices = []
    negative_matrices = []
    for group_index, group in enumerate(groups):
        group_items = [item for item in train_items if item.structure in group]
        group_templates = [train_templates[structure] for structure in group]
        next_group = groups[(group_index + 1) % len(groups)]
        support24 = group_templates + [train_templates[s] for s in next_group[:4]]
        negatives = generate_negatives(
            group_items, per_item=corruptions_per_item,
            seed=seed + 1000 + group_index, mix=mix)
        cross_items = [item for item in train_items
                       if item.structure not in group]
        cross = [cross_items[int(rng.integers(0, len(cross_items)))]
                 for _ in range(len(group_items))]
        for support in (group_templates, support24):
            positive_matrices.append(feature_fn(group_items, support))
            negative_matrices.append(
                feature_fn(negatives + cross, support))
    positive = torch.cat(positive_matrices, 0)
    negative = torch.cat(negative_matrices, 0)
    mean = positive.mean(dim=0)
    std = positive.std(dim=0).clamp(min=1e-6)
    train_x = torch.cat(
        [(positive - mean) / std, (negative - mean) / std], 0).to(device)
    train_y = torch.cat([
        torch.ones(positive.shape[0]), torch.zeros(negative.shape[0])]).to(device)
    head = PairHead(train_x.shape[1]).to(device)
    optimizer = torch.optim.AdamW(head.parameters(), lr=1e-3, weight_decay=1e-4)
    loss_fn = nn.BCEWithLogitsLoss(
        pos_weight=torch.tensor(3.0, device=device))
    for _ in range(1000):
        indices = torch.randint(0, train_x.shape[0], (256,), device=device)
        loss = loss_fn(head(train_x[indices]), train_y[indices])
        optimizer.zero_grad()
        loss.backward()
        optimizer.step()
    head.eval()
    return head, mean, std, {
        "positives": int(positive.shape[0]),
        "negatives": int(negative.shape[0]),
        "input_dim": int(train_x.shape[1]),
    }


def save_rich_head(path, head, mean, std, feature_mode, include_local, mix):
    torch.save({
        "state_dict": head.state_dict(),
        "mean": mean,
        "std": std,
        "input_dim": head.input_dim,
        "feature_mode": feature_mode,
        "include_local": bool(include_local),
        "negative_mix": list(mix),
    }, path)


def load_rich_head(path, device):
    data = torch.load(path, map_location=device)
    head = PairHead(int(data["input_dim"])).to(device)
    head.load_state_dict(data["state_dict"])
    head.eval()
    return head, data

