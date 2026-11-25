"""Class-agnostic pair-feature rejection head for WI-12.

The head operates on the shared encoder's embeddings and uses the top-1
template as the only class-specific input. It has no per-rune parameters and
does not change the shared preprocessing.
"""

from __future__ import annotations

import numpy as np
import torch
import torch.nn as nn

from topo_raster_rejection import FEATURE_NAMES
from topo_raster_rejection_calibration import score_and_embeddings


def pair_features(case_embeddings, template_embeddings, scores, features):
    top_index = scores.argmax(dim=1)
    case_summary = case_embeddings.mean(dim=1)
    template_summary = template_embeddings[top_index].mean(dim=1)
    product = case_summary * template_summary
    difference = (case_summary - template_summary).abs()
    summaries = torch.stack(
        [features[name] for name in FEATURE_NAMES[:-1]], dim=1)
    support_size = template_embeddings.shape[0]
    size = torch.full_like(
        summaries[:, :1],
        float(np.log2(max(2, support_size)) / np.log2(80)))
    return torch.cat(
        [case_summary, template_summary, product, difference, summaries, size],
        dim=1)


class PairHead(nn.Module):
    def __init__(self, input_dim: int, hidden: int = 256):
        super().__init__()
        self.input_dim = input_dim
        self.net = nn.Sequential(
            nn.Linear(input_dim, hidden),
            nn.SiLU(inplace=True),
            nn.Linear(hidden, hidden // 4),
            nn.SiLU(inplace=True),
            nn.Linear(hidden // 4, 1),
        )

    def forward(self, features: torch.Tensor) -> torch.Tensor:
        return self.net(features).squeeze(-1)


@torch.no_grad()
def compute_pair(model, case_items, template_items, rotation_group,
                 centering, rotation_pool, rotation_topk, device):
    case_embeddings, template_embeddings, scores, features = \
        score_and_embeddings(
            model, case_items, template_items, rotation_group, centering,
            rotation_pool, rotation_topk, device)
    return pair_features(
        case_embeddings, template_embeddings, scores, features)


def apply_head(head, mean, std, matrix, device):
    mean = mean.to(matrix.device)
    std = std.to(matrix.device)
    matrix = (matrix - mean) / std.clamp(min=1e-6)
    return head(matrix.to(device)).detach().cpu()


def train_pair_head(model, train_items, train_structures, train_templates,
                    rotation_group, centering, rotation_pool, rotation_topk,
                    device, mix, seed=23100):
    from topo_raster_rejection import generate_negatives

    rng = np.random.default_rng(seed)
    structures = sorted(train_structures)
    groups = [structures[index:index + 20] for index in range(0, 80, 20)]
    positive_matrices = []
    negative_matrices = []
    for group_index, group in enumerate(groups):
        group_items = [item for item in train_items if item.structure in group]
        group_templates = [train_templates[structure] for structure in group]
        next_group = groups[(group_index + 1) % len(groups)]
        support24 = group_templates + [train_templates[s] for s in next_group[:4]]
        negatives = generate_negatives(
            group_items, per_item=2, seed=seed + 1000 + group_index, mix=mix)
        cross_items = [item for item in train_items
                       if item.structure not in group]
        cross = [cross_items[int(rng.integers(0, len(cross_items)))]
                 for _ in range(len(group_items))]
        for support in (group_templates, support24):
            positive_matrices.append(compute_pair(
                model, group_items, support, rotation_group, centering,
                rotation_pool, rotation_topk, device))
            negative_matrices.append(compute_pair(
                model, negatives + cross, support, rotation_group, centering,
                rotation_pool, rotation_topk, device))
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


def save_head(path, head, mean, std):
    torch.save({
        "state_dict": head.state_dict(),
        "mean": mean,
        "std": std,
        "input_dim": head.input_dim,
        "feature_names": list(FEATURE_NAMES),
    }, path)


def load_head(path, device):
    data = torch.load(path, map_location=device)
    head = PairHead(int(data["input_dim"])).to(device)
    head.load_state_dict(data["state_dict"])
    head.eval()
    return head, data["mean"], data["std"]

