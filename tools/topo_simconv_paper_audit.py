#!/usr/bin/env python3
"""Equation-(12)/(13) SimConv geometry candidate for validation only.

The paper does not supply an author implementation or specify every discrete
choice. This is an auditable implementation of the printed equations under
explicit finite approximations, not a verified reproduction of SREN.
"""
from __future__ import annotations

import math
import numpy as np
import torch
import torch.nn as nn
import torch.nn.functional as F

from topo_simconv_reference import _make_basis


class PaperEquationGeometry(nn.Module):
    def __init__(self):
        super().__init__()
        # Same fixed reference filter/support as the earlier experimental
        # implementation, but retain the paper's per-complex-basis NCC.
        basis, _, lookup = _make_basis()
        count = basis.shape[0] // 2
        complex_norm = (basis[:count].square() + basis[count:].square()).sum((1, 2, 3)).sqrt().clamp_min(1e-12)
        basis = basis / torch.cat((complex_norm, complex_norm))[:, None, None, None]
        # The paper defines f*H using f(x-t); torch.conv2d evaluates f(x+t).
        basis = basis.flip((-2, -1))
        a, b = .5, 4.
        omega = 2 * math.pi / math.log(b / a)
        frequencies = [(u, v) for u in range(-3, 4) for v in range(-2, 3)]
        candidates = []
        for scale in (.5, 2**-.5, 1., 2**.5, 2.):
            for i in range(32):
                gamma = i * 2 * math.pi / 32
                c = np.array([scale * np.exp(-1j * (u * gamma + v * omega * math.log(scale)))
                              for u, v in frequencies])
                candidates.append(np.concatenate((c.real, -c.imag)))
        self.register_buffer('basis', basis)
        self.register_buffer('phases', torch.tensor(np.asarray(candidates), dtype=torch.float32))
        self.register_buffer('lookup', lookup)
        self.kernel = basis.shape[-1]

    def components(self, x):
        with torch.autocast(device_type=x.device.type, enabled=False):
            # The paper leaves the multi-channel reduction unspecified.
            signal = x.float().mean(dim=1, keepdim=True)
            mean = F.avg_pool2d(signal, self.kernel, 1, self.kernel // 2, count_include_pad=True)
            mean2 = F.avg_pool2d(signal.square(), self.kernel, 1, self.kernel // 2, count_include_pad=True)
            norm = ((mean2 - mean.square()).clamp_min(0) * self.kernel**2).sqrt()
            responses = F.conv2d(signal, self.basis, padding=self.kernel // 2) / norm.clamp_min(1e-5)
            scores = torch.einsum('kh,bhij->bkij', self.phases, responses)
            return signal, norm, responses, scores

    def forward(self, x):
        _, norm, _, scores = self.components(x)
        geometry = self.lookup[scores.argmax(dim=1)].permute(0, 3, 1, 2)
        identity = torch.tensor([1., 1., 0.], device=x.device).view(1, 3, 1, 1)
        return torch.where(norm < 1e-5, identity, geometry)
