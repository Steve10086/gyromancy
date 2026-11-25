"""Scale-aware complete-raster template matcher.

The input is the full padded glyph raster. A shared CNN builds a feature
pyramid. Foreground tokens from each level carry:

- a coordinate normalized to the glyph's own bounding box;
- the glyph's physical extent scalar;
- a feature-level embedding.

Template and case tokens then use self-attention and bidirectional
cross-attention. There is no rotation branch, class head, point input, skeleton,
or per-template parameter.
"""

from __future__ import annotations

import math

import torch
import torch.nn as nn
import torch.nn.functional as F

TOKENS_PER_LEVEL = 64


class SelfAttention(nn.Module):
    def __init__(self, dim: int = 128, heads: int = 4):
        super().__init__()
        self.attn = nn.MultiheadAttention(dim, heads, batch_first=True)
        self.norm1 = nn.LayerNorm(dim)
        self.norm2 = nn.LayerNorm(dim)
        self.ff = nn.Sequential(
            nn.Linear(dim, dim * 2), nn.ReLU(inplace=True),
            nn.Linear(dim * 2, dim),
        )

    def forward(self, x, mask):
        y, _ = self.attn(x, x, x, key_padding_mask=mask <= 0, need_weights=False)
        x = self.norm1(x + y)
        return self.norm2(x + self.ff(x)) * mask.unsqueeze(-1)


class CrossAttention(nn.Module):
    def __init__(self, dim: int = 128, heads: int = 4):
        super().__init__()
        self.attn = nn.MultiheadAttention(dim, heads, batch_first=True)
        self.norm1 = nn.LayerNorm(dim)
        self.norm2 = nn.LayerNorm(dim)
        self.ff = nn.Sequential(
            nn.Linear(dim, dim * 2), nn.ReLU(inplace=True),
            nn.Linear(dim * 2, dim),
        )

    def forward(self, query, key, query_mask, key_mask):
        y, _ = self.attn(query, key, key, key_padding_mask=key_mask <= 0,
                         need_weights=False)
        x = self.norm1(query + y)
        x = self.norm2(x + self.ff(x))
        return x * query_mask.unsqueeze(-1)


class AttentionPool(nn.Module):
    def __init__(self, dim: int = 128):
        super().__init__()
        self.query = nn.Parameter(torch.randn(1, 1, dim) * 0.02)

    def forward(self, x, mask):
        scores = (x * self.query).sum(dim=-1) / math.sqrt(x.shape[-1])
        scores = scores.masked_fill(mask <= 0, -1e9)
        weights = torch.softmax(scores, dim=1) * mask
        weights = weights / weights.sum(dim=1, keepdim=True).clamp(min=1e-6)
        return (x * weights.unsqueeze(-1)).sum(dim=1)


class PyramidEncoder(nn.Module):
    def __init__(self, dim: int = 128):
        super().__init__()
        self.stem = nn.Sequential(
            nn.Conv2d(1, 32, 3, stride=2, padding=1),
            nn.BatchNorm2d(32),
            nn.ReLU(inplace=True),
        )
        self.level1 = nn.Sequential(
            nn.Conv2d(32, 64, 3, stride=2, padding=1),
            nn.BatchNorm2d(64),
            nn.ReLU(inplace=True),
        )
        self.level2 = nn.Sequential(
            nn.Conv2d(64, 96, 3, stride=2, padding=1),
            nn.BatchNorm2d(96),
            nn.ReLU(inplace=True),
        )
        self.level3 = nn.Sequential(
            nn.Conv2d(96, dim, 3, stride=2, padding=1),
            nn.BatchNorm2d(dim),
            nn.ReLU(inplace=True),
        )
        self.level_projections = nn.ModuleList([
            nn.Conv2d(64, dim, 1),
            nn.Conv2d(96, dim, 1),
            nn.Conv2d(dim, dim, 1),
        ])
        self.level_embedding = nn.Parameter(torch.randn(3, dim) * 0.02)
        self.coord_projection = nn.Sequential(
            nn.Linear(2, dim), nn.ReLU(inplace=True),
            nn.Linear(dim, dim),
        )
        self.scale_projection = nn.Sequential(
            nn.Linear(2, dim), nn.ReLU(inplace=True),
            nn.Linear(dim, dim),
        )
        self.dropout = nn.Dropout(0.10)

    @staticmethod
    def bounding_box(mask: torch.Tensor):
        """Return center x/y and max extent in canvas-normalized coordinates."""
        active = mask > 0
        batch = mask.shape[0]
        center = torch.zeros((batch, 2), device=mask.device, dtype=mask.dtype)
        extent = torch.ones((batch, 1), device=mask.device, dtype=mask.dtype)
        for index in range(batch):
            ys, xs = torch.where(active[index])
            if xs.numel() == 0:
                center[index] = 0.5
                continue
            width = mask.shape[-1]
            height = mask.shape[-2]
            min_x, max_x = xs.min(), xs.max()
            min_y, max_y = ys.min(), ys.max()
            center[index, 0] = ((min_x + max_x).float() + 1.0) / (2.0 * width)
            center[index, 1] = ((min_y + max_y).float() + 1.0) / (2.0 * height)
            extent[index, 0] = torch.maximum(max_x - min_x + 1, max_y - min_y + 1).float() / max(width, height)
        return center, extent

    def level_tokens(self, features, text_mask, level_index, center, bbox_extent, scale_extent):
        batch, channels, height, width = features.shape
        mask = F.adaptive_max_pool2d(text_mask, (height, width)).flatten(1) > 0
        tokens = features.flatten(2).transpose(1, 2)
        ys = (torch.arange(height, device=features.device, dtype=features.dtype) + 0.5) / height
        xs = (torch.arange(width, device=features.device, dtype=features.dtype) + 0.5) / width
        grid_y, grid_x = torch.meshgrid(ys, xs, indexing="ij")
        rel_x = (grid_x.unsqueeze(0) - center[:, 0, None, None]) / (bbox_extent[:, 0, None, None] + 1e-6)
        rel_y = (grid_y.unsqueeze(0) - center[:, 1, None, None]) / (bbox_extent[:, 0, None, None] + 1e-6)
        coordinates = torch.stack([rel_x, rel_y], dim=-1).reshape(batch, height * width, 2)
        tokens = tokens + self.coord_projection(coordinates)
        tokens = tokens + self.level_embedding[level_index].view(1, 1, -1)
        scale = torch.stack([
            scale_extent[:, 0],
            torch.full_like(scale_extent[:, 0], float(level_index) / 2.0),
        ], dim=1)
        tokens = tokens + self.scale_projection(scale).unsqueeze(1)
        return self.pick_tokens(tokens, mask)

    @staticmethod
    def pick_tokens(tokens, mask, limit: int = TOKENS_PER_LEVEL):
        batch, count, dim = tokens.shape
        chosen = []
        chosen_mask = []
        for index in range(batch):
            valid = torch.where(mask[index])[0]
            if valid.numel() == 0:
                item = torch.zeros((limit, dim), device=tokens.device, dtype=tokens.dtype)
                item_mask = torch.zeros((limit,), device=tokens.device, dtype=torch.float32)
                # Keep one neutral token so fully padded attention cannot NaN.
                item_mask[0] = 1.0
                chosen.append(item)
                chosen_mask.append(item_mask)
                continue
            scores = tokens[index, valid].norm(dim=-1)
            order = torch.argsort(scores, descending=True)[:limit]
            selected = valid[order]
            item = torch.zeros((limit, dim), device=tokens.device, dtype=tokens.dtype)
            item_mask = torch.zeros((limit,), device=tokens.device, dtype=torch.float32)
            item[:selected.numel()] = tokens[index, selected]
            item_mask[:selected.numel()] = 1.0
            chosen.append(item)
            chosen_mask.append(item_mask)
        return torch.stack(chosen), torch.stack(chosen_mask)

    def forward(self, raster: torch.Tensor, extent: torch.Tensor):
        mask = (raster[:, 0] > 0).float()
        center, bbox_extent = self.bounding_box(mask)
        # For a 128 canvas: 32x32, 16x16 and 8x8 feature levels.
        l1 = self.level1(self.stem(raster))
        l2 = self.level2(l1)
        l3 = self.level3(l2)
        all_tokens = []
        all_masks = []
        for level_index, features in enumerate((l1, l2, l3)):
            features = self.level_projections[level_index](features)
            tokens, token_mask = self.level_tokens(
                features, mask, level_index, center, bbox_extent, extent)
            all_tokens.append(tokens)
            all_masks.append(token_mask)
        return (torch.cat(all_tokens, dim=1),
                torch.cat(all_masks, dim=1),
                bbox_extent)


class RasterPairMatcher(nn.Module):
    def __init__(self, dim: int = 128):
        super().__init__()
        self.encoder = PyramidEncoder(dim)
        self.template_self = nn.ModuleList([SelfAttention(dim) for _ in range(2)])
        self.case_self = nn.ModuleList([SelfAttention(dim) for _ in range(2)])
        self.template_cross = nn.ModuleList([CrossAttention(dim) for _ in range(2)])
        self.case_cross = nn.ModuleList([CrossAttention(dim) for _ in range(2)])
        self.template_pool = AttentionPool(dim)
        self.case_pool = AttentionPool(dim)
        self.size_projection = nn.Sequential(
            nn.Linear(4, 16), nn.ReLU(inplace=True),
            nn.Linear(16, 16), nn.ReLU(inplace=True),
        )
        self.relation = nn.Sequential(
            nn.Linear(dim * 4 + 16, 256), nn.ReLU(inplace=True),
            nn.Dropout(0.10),
            nn.Linear(256, 128), nn.ReLU(inplace=True),
            nn.Linear(128, 1),
        )

    def encode(self, raster, extent, layers):
        tokens, mask, bbox_extent = self.encoder(raster, extent)
        for layer in layers:
            tokens = layer(tokens, mask)
        return tokens, mask, bbox_extent

    def forward(self, template, template_extent, case, case_extent):
        template_tokens, template_mask, _ = self.encode(
            template, template_extent, self.template_self)
        case_tokens, case_mask, _ = self.encode(
            case, case_extent, self.case_self)
        template_context = template_tokens
        case_context = case_tokens
        for layer in self.template_cross:
            template_context = layer(template_context, case_tokens,
                                     template_mask, case_mask)
        for layer in self.case_cross:
            case_context = layer(case_context, template_tokens,
                                 case_mask, template_mask)
        template_vector = self.template_pool(template_context, template_mask)
        case_vector = self.case_pool(case_context, case_mask)
        size = torch.cat([
            template_extent,
            case_extent,
            (template_extent - case_extent).abs(),
            template_extent * case_extent,
        ], dim=1)
        relation = torch.cat([
            template_vector,
            case_vector,
            (template_vector - case_vector).abs(),
            template_vector * case_vector,
            self.size_projection(size),
        ], dim=1)
        return self.relation(relation).squeeze(1)
