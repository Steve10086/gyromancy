"""Shared synthetic-only rejection calibration helpers for WI-12."""

from __future__ import annotations

import numpy as np
import torch

from topo_raster_model_v2 import (prepare_embeddings, rotation_group_scores)
from topo_raster_rejection import feature_matrix, score_features


def stack(items, key):
    return torch.from_numpy(np.stack([getattr(item, key) for item in items])).unsqueeze(1)


@torch.no_grad()
def embeddings_for(model, items, key, rotation_group, device, batch_size=64):
    data = stack(items, key)
    outputs = []
    for start in range(0, data.shape[0], batch_size):
        chunk = data[start:start + batch_size].to(device)
        outputs.append(model.rotation_encode(chunk, rotation_group).cpu())
    return torch.cat(outputs, 0)


@torch.no_grad()
def score_and_embeddings(model, case_items, template_items, rotation_group,
                         centering, rotation_pool, rotation_topk, device):
    template_raw = embeddings_for(
        model, template_items, "template_mask", rotation_group, device)
    case_raw = embeddings_for(
        model, case_items, "mask", rotation_group, device)
    case_embeddings, template_embeddings = prepare_embeddings(
        case_raw, template_raw, centering)
    topk = rotation_topk if rotation_pool == "topk" else 1
    scores = rotation_group_scores(
        case_embeddings, template_embeddings, topk=topk)
    logit_scale = float(model.logit_scale.exp().item())
    features = score_features(
        scores, case_embeddings, template_embeddings, logit_scale, topk)
    return case_embeddings, template_embeddings, scores, features


@torch.no_grad()
def score_and_features(model, case_items, template_items, rotation_group,
                       centering, rotation_pool, rotation_topk, device):
    _, _, scores, features = score_and_embeddings(
        model, case_items, template_items, rotation_group, centering,
        rotation_pool, rotation_topk, device)
    return scores, features


def percentile(values, fraction):
    if not values:
        return 0.0
    values = sorted(values)
    index = min(len(values) - 1, max(0, int(round(fraction * (len(values) - 1)))))
    return values[index]


def evaluate_scores(positive_scores, negative_scores, name):
    positive_scores = np.asarray(positive_scores, dtype=np.float64)
    negative_scores = np.asarray(negative_scores, dtype=np.float64)
    result = {"name": name}
    for label, fraction in (("p99", 0.99), ("p995", 0.995), ("p999", 0.999)):
        threshold = percentile(negative_scores.tolist(), fraction)
        tpr = float((positive_scores >= threshold).mean()) if positive_scores.size else 0.0
        fpr = float((negative_scores >= threshold).mean()) if negative_scores.size else 0.0
        result[label] = {
            "threshold": float(threshold),
            "tpr": tpr,
            "fpr": fpr,
            "balanced_accuracy": float(0.5 * (tpr + (1.0 - fpr))),
        }
    result["tpr_at_p99"] = result["p99"]["tpr"]
    result["balanced_at_p99"] = result["p99"]["balanced_accuracy"]
    return result


def head_feature_matrix(features, support_size):
    return feature_matrix(features, support_size)


