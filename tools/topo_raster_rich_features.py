"""Local, geometric and rotation-coverage rejection features for WI-13.

These features are model-internal: the complete raster and the shared
preprocessing are unchanged. Local feature-grid matching samples the shared
encoder's feature maps at bbox-normalized coordinates (ROI-align style); it is
not an input-preprocessing resize.
"""

from __future__ import annotations

import math

import numpy as np
import torch
import torch.nn.functional as F
from scipy import ndimage

from topo_raster_model_v2 import affine_transform, rotation_angles
from topo_raster_pair_head import pair_features
from topo_raster_rejection_calibration import score_and_embeddings


def _bbox(mask: np.ndarray):
    ys, xs = np.where(mask > 0)
    if len(xs) == 0:
        return 0, 0, 1, 1
    top, left = int(ys.min()), int(xs.min())
    return top, left, int(ys.max() - ys.min() + 1), int(xs.max() - xs.min() + 1)


def _components(mask: np.ndarray) -> int:
    if mask.sum() <= 0:
        return 0
    return int(ndimage.label(mask > 0, structure=np.ones((3, 3)))[1])


def _occupancy(mask: np.ndarray, grid: int) -> np.ndarray:
    top, left, height, width = _bbox(mask)
    crop = torch.from_numpy(
        mask[top:top + height, left:left + width].astype(np.float32))[None, None]
    return F.adaptive_avg_pool2d(crop, (grid, grid))[0, 0].numpy()


def _correlation(a: np.ndarray, b: np.ndarray) -> float:
    a = a.reshape(-1) - a.mean()
    b = b.reshape(-1) - b.mean()
    denominator = float(np.linalg.norm(a) * np.linalg.norm(b))
    return float((a * b).sum() / denominator) if denominator > 1e-8 else 0.0


def geometric_features(case_rasters: torch.Tensor,
                       template_rasters: torch.Tensor):
    case = case_rasters[:, 0].detach().cpu().numpy()
    template = template_rasters[:, 0].detach().cpu().numpy()
    rows = []
    for index in range(case.shape[0]):
        a = (case[index] > 0).astype(np.float32)
        b = (template[index] > 0).astype(np.float32)
        ta, la, ha, wa = _bbox(a)
        tb, lb, hb, wb = _bbox(b)
        extent_a = max(ha, wa)
        extent_b = max(hb, wb)
        aspect_a = wa / max(1.0, ha)
        aspect_b = wb / max(1.0, hb)
        density_a = a.sum() / max(1.0, ha * wa)
        density_b = b.sum() / max(1.0, hb * wb)
        ratio_a = a.sum() / (128.0 * 128.0)
        ratio_b = b.sum() / (128.0 * 128.0)
        comp_a = _components(a)
        comp_b = _components(b)
        occ_a4 = _occupancy(a, 4)
        occ_b4 = _occupancy(b, 4)
        occ_a6 = _occupancy(a, 6)
        occ_b6 = _occupancy(b, 6)
        rows.append([
            math.log(max(1.0, extent_a) / max(1.0, extent_b)),
            aspect_a, aspect_b,
            abs(math.log(max(1e-3, aspect_a) / max(1e-3, aspect_b))),
            density_a, density_b, density_a - density_b,
            ratio_a, ratio_b, ratio_a - ratio_b,
            float(comp_a), float(comp_b), float(comp_a - comp_b),
            _correlation(occ_a4, occ_b4),
            float(np.abs(occ_a4 - occ_b4).mean()),
            _correlation(occ_a6, occ_b6),
            float(np.abs(occ_a6 - occ_b6).mean()),
        ])
    return torch.tensor(rows, dtype=torch.float32)


def rotation_features(case_embeddings, template_embeddings, scores):
    count, templates, rotations = (
        case_embeddings.shape[0], template_embeddings.shape[0],
        case_embeddings.shape[1])
    top_index = scores.argmax(dim=1)
    top_template = template_embeddings[top_index]
    similarities = torch.einsum(
        "nkd,nld->nkl", case_embeddings, top_template).reshape(count, -1)
    top1 = similarities.amax(dim=1)
    mean_all = similarities.mean(dim=1)
    median_all = similarities.median(dim=1).values
    std_all = similarities.std(dim=1, unbiased=False)
    frac05 = (similarities >= 0.5).float().mean(dim=1)
    frac07 = (similarities >= 0.7).float().mean(dim=1)
    best_templates = []
    for rotation in range(rotations):
        sim = torch.einsum(
            "nd,tld->ntl", case_embeddings[:, rotation], template_embeddings)
        best_templates.append(sim.amax(dim=2).argmax(dim=1))
    best_templates = torch.stack(best_templates, dim=1)
    stability = (best_templates == top_index[:, None]).float().mean(dim=1)
    counts = torch.zeros(count, templates, device=scores.device)
    counts.scatter_add_(
        1, best_templates,
        torch.ones_like(best_templates, dtype=counts.dtype))
    probabilities = counts / max(1, rotations)
    entropy = -(probabilities * torch.log(probabilities + 1e-9)).sum(dim=1)
    return torch.stack([
        top1 - mean_all,
        top1 - median_all,
        std_all,
        frac05,
        frac07,
        stability,
        entropy,
    ], dim=1)


def _grid_for_rasters(rasters: torch.Tensor, grid: int) -> torch.Tensor:
    masks = rasters[:, 0].detach().cpu().numpy()
    count = masks.shape[0]
    xs = torch.empty(count, grid, dtype=torch.float32)
    ys = torch.empty(count, grid, dtype=torch.float32)
    for index in range(count):
        top, left, height, width = _bbox((masks[index] > 0).astype(np.float32))
        xs[index] = (left + (torch.arange(grid) + 0.5) / grid * width) / 128 * 2 - 1
        ys[index] = (top + (torch.arange(grid) + 0.5) / grid * height) / 128 * 2 - 1
    grid_x = xs[:, None, :].expand(count, grid, grid)
    grid_y = ys[:, :, None].expand(count, grid, grid)
    return torch.stack([grid_x, grid_y], dim=-1)


@torch.no_grad()
def local_grid_features(model, case_rasters: torch.Tensor,
                        template_rasters: torch.Tensor, level: int = 1,
                        grid: int = 6, batch_size: int = 64):
    device = next(model.parameters()).device
    outputs = []
    for start in range(0, case_rasters.shape[0], batch_size):
        case_batch = case_rasters[start:start + batch_size].to(device)
        template_batch = template_rasters[start:start + batch_size].to(device)
        case_maps = F.normalize(
            model.feature_maps(case_batch, level), dim=1)
        template_maps = F.normalize(
            model.feature_maps(template_batch, level), dim=1)
        case_sampled = F.grid_sample(
            case_maps, _grid_for_rasters(case_batch, grid).to(device),
            mode="bilinear", padding_mode="zeros", align_corners=False)
        template_sampled = F.grid_sample(
            template_maps, _grid_for_rasters(template_batch, grid).to(device),
            mode="bilinear", padding_mode="zeros", align_corners=False)
        cosine = (F.normalize(case_sampled, dim=1)
                  * F.normalize(template_sampled, dim=1)).sum(dim=1)
        flat = cosine.reshape(cosine.shape[0], -1)
        quantile = torch.quantile(flat, 0.1, dim=1)
        median = flat.median(dim=1).values
        outputs.append(torch.stack([
            flat.mean(dim=1),
            flat.amin(dim=1),
            quantile,
            median,
            flat.amax(dim=1),
            (flat >= 0.5).float().mean(dim=1),
            (flat >= 0.7).float().mean(dim=1),
            (flat >= 0.8).float().mean(dim=1),
        ], dim=1).cpu())
    return torch.cat(outputs, 0)


def _stack(items, key):
    return torch.from_numpy(
        np.stack([getattr(item, key) for item in items])).unsqueeze(1)


@torch.no_grad()
def rich_pair_features(model, case_items, template_items, rotation_group,
                       centering, rotation_pool, rotation_topk, device,
                       include_local: bool = True, level: int = 1,
                       grid: int = 6):
    case_embeddings, template_embeddings, scores, features = \
        score_and_embeddings(
            model, case_items, template_items, rotation_group, centering,
            rotation_pool, rotation_topk, device)
    old = pair_features(
        case_embeddings, template_embeddings, scores, features)
    top_index = scores.argmax(dim=1)
    top_template_embedding = template_embeddings[top_index]
    similarity = torch.einsum(
        "nkd,nld->nkl", case_embeddings, top_template_embedding)
    count, rotations = case_embeddings.shape[0], case_embeddings.shape[1]
    best = similarity.reshape(count, -1).argmax(dim=1)
    case_angle_index = (best // rotations).cpu().tolist()
    template_angle_index = (best % rotations).cpu().tolist()
    angles = rotation_angles(rotations)
    case_degrees = torch.tensor(
        [angles[index] for index in case_angle_index],
        device=device, dtype=torch.float32)
    template_degrees = torch.tensor(
        [angles[index] for index in template_angle_index],
        device=device, dtype=torch.float32)
    case_rasters = _stack(case_items, "mask").to(device)
    template_rasters = _stack(template_items, "template_mask").to(device)
    top_template_rasters = template_rasters[top_index.to(device)]
    rotated_case = affine_transform(
        case_rasters, case_degrees,
        torch.ones(count, device=device), torch.zeros(count, 2, device=device))
    rotated_template = affine_transform(
        top_template_rasters, template_degrees,
        torch.ones(count, device=device), torch.zeros(count, 2, device=device))
    geometry = geometric_features(rotated_case, rotated_template)
    rotation = rotation_features(
        case_embeddings, template_embeddings, scores)
    pieces = [old, geometry, rotation]
    if include_local:
        local = local_grid_features(
            model, rotated_case, rotated_template, level=level, grid=grid)
        pieces.append(local.cpu())
    return torch.cat(pieces, dim=1)

