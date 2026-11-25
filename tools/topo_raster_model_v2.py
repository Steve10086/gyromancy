"""WI-11 complete-raster metric matcher (round 2).

One shared CNN encoder maps a complete preprocessed glyph raster to an
L2-normalized embedding. Template and case use the exact same encoder and the
same input path. Matching is cosine similarity (optionally with a symmetric
relative-rotation group). There is no class head, no per-rune parameter, no
point/skeleton input, and no input resize in the shared preprocessing.

The model only adds model-internal operations on the complete 128x128 canvas:

- multi-scale masked average / max pooling over the foreground;
- at inference a deterministic rotation group is applied to *both* the
  template and the case with the same angles, and the score is the maximum
  cosine over all relative rotations. This is rotation handling inside the
  model, applied symmetrically. It does not crop, resize, or resample the
  shared preprocessing canvas to a new canonical resolution.
"""

from __future__ import annotations

import math

import torch
import torch.nn as nn
import torch.nn.functional as F


def _affine_theta(degrees, scale, shift, size, device, dtype):
    """Build an affine_grid theta for rotation + scale + translation.

    `degrees` [B] is the rotation of the image content in degrees, `scale` [B]
    is the zoom factor, `shift` [B, 2] is a translation in canvas-normalized
    units (x right, y down, -1..1 across the canvas).
    """
    batch = degrees.shape[0]
    theta = degrees * math.pi / 180.0
    cos = torch.cos(theta)
    sin = torch.sin(theta)
    # Inverse mapping: input = R(-theta) * (output - shift) / scale.
    m00 = cos / scale
    m01 = sin / scale
    m10 = -sin / scale
    m11 = cos / scale
    tx = -(m00 * shift[:, 0] + m01 * shift[:, 1])
    ty = -(m10 * shift[:, 0] + m11 * shift[:, 1])
    return torch.stack([
        torch.stack([m00, m01, tx], dim=1),
        torch.stack([m10, m11, ty], dim=1),
    ], dim=1)


def affine_transform(raster: torch.Tensor, degrees, scale, shift) -> torch.Tensor:
    """Rotate/scale/translate a batch of canvases with zero padding."""
    batch = raster.shape[0]
    size = raster.shape[-1]
    size = raster.shape[-2] if raster.shape[-2] != size else size
    degrees = torch.as_tensor(degrees, device=raster.device, dtype=raster.dtype)
    scale = torch.as_tensor(scale, device=raster.device, dtype=raster.dtype)
    shift = torch.as_tensor(shift, device=raster.device, dtype=raster.dtype)
    if degrees.numel() == 1:
        degrees = degrees.expand(batch)
    if scale.numel() == 1:
        scale = scale.expand(batch)
    if shift.numel() == 2:
        shift = shift.expand(batch, 2)
    theta = _affine_theta(degrees, scale, shift, size, raster.device, raster.dtype)
    grid = F.affine_grid(theta, raster.shape, align_corners=False)
    return F.grid_sample(raster, grid, mode="bilinear", padding_mode="zeros",
                         align_corners=False)


def rotation_angles(count: int) -> list[float]:
    if count <= 1:
        return [0.0]
    return [360.0 * index / count for index in range(count)]


class ResidualBlock(nn.Module):
    def __init__(self, channels: int, groups: int = 8):
        super().__init__()
        self.conv1 = nn.Conv2d(channels, channels, 3, padding=1, bias=False)
        self.norm1 = nn.GroupNorm(groups, channels)
        self.conv2 = nn.Conv2d(channels, channels, 3, padding=1, bias=False)
        self.norm2 = nn.GroupNorm(groups, channels)

    def forward(self, x):
        y = F.silu(self.norm1(self.conv1(x)))
        y = self.norm2(self.conv2(y))
        return F.silu(x + y)


class Stage(nn.Module):
    def __init__(self, in_channels: int, out_channels: int, blocks: int):
        super().__init__()
        layers = [
            nn.Conv2d(in_channels, out_channels, 3, stride=2, padding=1, bias=False),
            nn.GroupNorm(8, out_channels),
            nn.SiLU(inplace=True),
        ]
        layers.extend(ResidualBlock(out_channels) for _ in range(blocks))
        self.body = nn.Sequential(*layers)

    def forward(self, x):
        return self.body(x)


class RasterMetricMatcher(nn.Module):
    """Shared-raster embedding model with a symmetric rotation-group scorer."""

    arch = "raster_metric_v2"

    def __init__(self, dim: int = 128, widths=(64, 128, 192, 256),
                 blocks=(2, 2, 2, 2), multi_scale: bool = True,
                 stem_level: bool = False):
        super().__init__()
        self.dim = dim
        self.multi_scale = multi_scale
        self.stem_level = stem_level
        self.logit_scale = nn.Parameter(torch.tensor(math.log(10.0)))
        self.stem = nn.Sequential(
            nn.Conv2d(1, 32, 3, padding=1, bias=False),
            nn.GroupNorm(8, 32),
            nn.SiLU(inplace=True),
            nn.Conv2d(32, 32, 3, padding=1, bias=False),
            nn.GroupNorm(8, 32),
            nn.SiLU(inplace=True),
        )
        stages = []
        in_channels = 32
        for out_channels, block_count in zip(widths, blocks):
            stages.append(Stage(in_channels, out_channels, block_count))
            in_channels = out_channels
        self.stages = nn.ModuleList(stages)
        self.level_embedding = nn.Parameter(torch.randn(len(widths), dim) * 0.02)
        self.level_projection = nn.ModuleList([
            nn.Sequential(
                nn.Linear(out_channels * 2, dim),
                nn.LayerNorm(dim),
                nn.SiLU(inplace=True),
            )
            for out_channels in widths
        ])
        if stem_level:
            self.stem_projection = nn.Sequential(
                nn.Linear(32 * 2, dim),
                nn.LayerNorm(dim),
                nn.SiLU(inplace=True),
            )
            self.stem_embedding = nn.Parameter(torch.randn(dim) * 0.02)
        head_in = dim * (len(widths) if multi_scale else 1)
        self.head = nn.Sequential(
            nn.Linear(head_in, dim * 2),
            nn.LayerNorm(dim * 2),
            nn.SiLU(inplace=True),
            nn.Dropout(0.10),
            nn.Linear(dim * 2, dim),
            nn.LayerNorm(dim),
        )

    @staticmethod
    def _pool(features: torch.Tensor, mask: torch.Tensor):
        weight = mask.sum(dim=(2, 3)).clamp(min=1.0)
        average = (features * mask).sum(dim=(2, 3)) / weight
        large = features.masked_fill(mask <= 0, -1e4)
        maximum = large.amax(dim=(2, 3))
        has_foreground = (mask.sum(dim=(2, 3)) > 0).to(features.dtype)
        maximum = maximum * has_foreground
        return torch.cat([average, maximum], dim=1)

    def feature_maps(self, raster: torch.Tensor, level: int = 1) -> torch.Tensor:
        """Return an intermediate feature map for the shared encoder.

        level 0 = 64x64, level 1 = 32x32, level 2 = 16x16, level 3 = 8x8.
        This is used only for model-internal rejection features; the complete
        raster and the shared preprocessing are unchanged.
        """
        features = self.stem(raster)
        for index, stage in enumerate(self.stages):
            features = stage(features)
            if index == level:
                return features
        return features

    def encode(self, raster: torch.Tensor) -> torch.Tensor:
        """Return the raw (unnormalized) shared embedding."""
        mask = (raster > 0).to(raster.dtype)
        features = self.stem(raster)
        stem_summary = None
        if self.stem_level:
            stem_summary = (self.stem_projection(self._pool(features, mask))
                            + self.stem_embedding.view(1, -1))
        summaries = []
        for index, stage in enumerate(self.stages):
            features = stage(features)
            if not self.multi_scale and index != len(self.stages) - 1:
                continue
            level_mask = F.adaptive_max_pool2d(mask, features.shape[-2:])
            pooled = self._pool(features, level_mask)
            summary = self.level_projection[index](pooled)
            summary = summary + self.level_embedding[index].view(1, -1)
            if index == 0 and stem_summary is not None:
                summary = summary + stem_summary
            summaries.append(summary)
        return self.head(torch.cat(summaries, dim=1))

    def forward(self, raster: torch.Tensor) -> torch.Tensor:
        return F.normalize(self.encode(raster), dim=1)

    @torch.no_grad()
    def rotation_encode(self, raster: torch.Tensor, count: int) -> torch.Tensor:
        """Return raw [B, count, D] embeddings for the same canvas at each angle."""
        embeddings = []
        for angle in rotation_angles(count):
            rotated = affine_transform(
                raster,
                torch.full((raster.shape[0],), angle, device=raster.device,
                           dtype=raster.dtype),
                torch.ones((raster.shape[0],), device=raster.device,
                           dtype=raster.dtype),
                torch.zeros((raster.shape[0], 2), device=raster.device,
                            dtype=raster.dtype),
            )
            embeddings.append(self.encode(rotated))
        return torch.stack(embeddings, dim=1)

    @torch.no_grad()
    def rotation_embeddings(self, raster: torch.Tensor, count: int) -> torch.Tensor:
        """Return normalized [B, count, D] embeddings for the same canvas."""
        return F.normalize(self.rotation_encode(raster, count), dim=2)


def support_centered(embeddings: torch.Tensor, reference: torch.Tensor) -> torch.Tensor:
    """SimpleShot-style support-set centering followed by L2 normalization.

    `reference` is the mean of the template embeddings in the current candidate
    set. The same reference is subtracted from templates and cases. This is
    class-agnostic, uses no labels, and has no per-rune parameters.
    """
    return F.normalize(embeddings - reference, dim=-1)


def prepare_embeddings(case_raw: torch.Tensor, template_raw: torch.Tensor,
                       centering: bool = True):
    """Normalize case/template embeddings with the singleton-support fallback.

    The support-set mean is only used when at least two templates are
    registered. With a single template (the natural new-runtime-rune case) the
    mean equals that template's own representation, so centering would remove
    the only reference direction. In that case we skip centering and compare
    plain L2-normalized embeddings.
    """
    use_centering = bool(centering) and template_raw.shape[0] >= 2
    if use_centering:
        dimensions = tuple(range(template_raw.dim() - 1))
        reference = template_raw.mean(dim=dimensions, keepdim=True)
        return (support_centered(case_raw, reference),
                support_centered(template_raw, reference))
    return (F.normalize(case_raw, dim=-1),
            F.normalize(template_raw, dim=-1))


def rotation_group_scores(case_embeddings: torch.Tensor,
                          template_embeddings: torch.Tensor,
                          topk: int = 1) -> torch.Tensor:
    """Aggregate cosine similarities over all relative rotations.

    Inputs are [cases, angles, dim] and [templates, angles, dim]. The operation
    is symmetric: both sides use the same rotation group. `topk=1` is the
    maximum; `topk>1` averages the strongest `topk` relative-rotation scores,
    which is a soft rotation-group pooling that is less sensitive to a single
    lucky alignment.
    """
    similarities = torch.einsum(
        "ckd,tld->ctkl", case_embeddings, template_embeddings)
    if topk <= 1:
        return similarities.amax(dim=(2, 3))
    flat = similarities.reshape(similarities.shape[0], similarities.shape[1], -1)
    count = min(int(topk), flat.shape[-1])
    return flat.topk(count, dim=-1).values.mean(dim=-1)

