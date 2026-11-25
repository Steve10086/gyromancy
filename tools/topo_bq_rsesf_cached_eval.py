#!/usr/bin/env python3
"""Cache fixed evaluation filters and template tokens for reconstruction eval."""
from __future__ import annotations

from unittest.mock import patch

import torch
import torch.nn as nn
import torch.nn.functional as F

import topo_bq_tran_reconstruct as original
import topo_bq_rsesf_reconstruct as reference


class CachedEvaluation(nn.Module):
    def __init__(self, model, data, ids, device, batch_size=64):
        super().__init__()
        model.eval()
        # Training leaves non-leaf temporary tensors (e.g. layer.filters and
        # sigma) on author layers. Deepcopying that live model fails after an
        # update, so restore the state into a fresh instance before conversion.
        fresh = type(model)().to(device).eval()
        fresh.load_state_dict(model.state_dict(), strict=True)
        self.encoder = reference.cached_inference_copy(fresh).to(device).eval()
        # The optimized model stores author-layer references in a plain list.
        # After replacement those layers are stale and may retain exported
        # kernel tensors; eval does not need the training-time cache list.
        if hasattr(self.encoder, '_filter_layers'):
            self.encoder._filter_layers.clear()
        del fresh
        self.ids = None
        self.lookup = {key: index for index, key in enumerate(sorted(set(ids)))}
        ordered = list(self.lookup)
        tokens = []
        with torch.inference_mode():
            for offset in range(0, len(ordered), batch_size):
                ids_chunk = torch.tensor(ordered[offset:offset+batch_size], device=device)
                images = data['target_masks'].index_select(0, ids_chunk).float()
                tokens.append(self.encoder.tokens(self.encoder.encode(images)))
        self.register_buffer('template_tokens', torch.cat(tokens, dim=0), persistent=False)

    def forward(self, query, template):
        if self.ids is None:
            raise RuntimeError('evaluation template indices were not supplied')
        qt = self.encoder.tokens(self.encoder.encode(query))
        tt = self.template_tokens.index_select(0, self.ids)
        params = self.encoder.field_parameters_from_tokens(qt, tt)
        grid = original.field.field_points(params, original.base.unit_grid(32, 32, len(params), query.device))
        return F.grid_sample(query.float(), grid, mode='bilinear', padding_mode='zeros', align_corners=False), params

    def evaluate(self, data, indices, device, csv_path=None, preview_path=None):
        original_make_batch = original.make_batch
        def make_batch_with_ids(data, chunk, device):
            self.ids = torch.tensor([self.lookup[ids[0]] for _, ids in chunk], device=device, dtype=torch.long)
            return original_make_batch(data, chunk, device)
        with patch.object(original, 'make_batch', make_batch_with_ids):
            return original.evaluate(self, data, indices, device, csv_path=csv_path, preview_path=preview_path)
