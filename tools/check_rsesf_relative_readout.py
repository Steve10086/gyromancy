#!/usr/bin/env python3
"""Preflight relative-group attention before starting the long training run."""
from __future__ import annotations

import json
import math

import torch
import torch.nn.functional as F

import topo_bq_rsesf_relative_readout as relative
import topo_bq_tran_reconstruct as original


def main():
    torch.set_num_threads(1)
    torch.manual_seed(4401)
    device = torch.device('cuda')
    model = relative.RelativeReadoutRSESF().to(device).eval()
    with torch.no_grad():
        model.group_bias.zero_()
        # The normal field head is intentionally identity-initialized. Give
        # this disposable probe a nonzero final layer to check the complete
        # readout path; training still uses the unchanged initialization.
        torch.nn.init.normal_(model.field_head[-1].weight, std=.01)
    q = torch.randn(1, 16, 32, 128, device=device, requires_grad=True)
    t = torch.randn_like(q, requires_grad=True)
    content, hist = model.cross_with_relative(q, t)
    weights, biases = model.field_cross.in_proj_weight, model.field_cross.in_proj_bias
    ql = F.linear(q.reshape(1,512,128), weights[:128], biases[:128]).reshape(1,512,4,32).transpose(1,2)
    kl = F.linear(t.reshape(1,512,128), weights[128:256], biases[128:256]).reshape(1,512,4,32).transpose(1,2)
    vl = F.linear(t.reshape(1,512,128), weights[256:], biases[256:]).reshape(1,512,4,32).transpose(1,2)
    attention = (ql @ kl.transpose(-2,-1) / math.sqrt(32)).softmax(-1)
    ref_content = (attention @ vl).transpose(1,2).reshape(1,512,128)
    ref_content = F.linear(ref_content, model.field_cross.out_proj.weight, model.field_cross.out_proj.bias)
    ref_content = ref_content.reshape(1,16,32,128).mean(2)
    # Explicitly sum over template spatial positions and then over query group.
    probabilities = attention.reshape(1,4,16,32,16,32).sum(4)
    reference = torch.zeros(1,4,16,56,device=device)
    for qi in range(32):
        for ti in range(32):
            index = int(model.relative_bin_index[qi*32+ti])
            reference[:,:,:,index] += probabilities[:,:,:,qi,ti] / 32
    reference = reference.permute(0,2,1,3).reshape(1,16,224)
    content_error = float((content-ref_content).abs().max())
    histogram_error = float((hist-reference).abs().max())
    if content_error > 2e-5 or histogram_error > 2e-5:
        raise AssertionError(f'attention/reference mismatch {content_error=} {histogram_error=}')

    # Cyclically reassigning target direction slots should shift the relative
    # orientation histogram exactly, rather than disappearing in a mean.
    rotated_t = t.reshape(1,16,8,4,128).roll(1,2).reshape_as(t)
    shifted_q = q.reshape(1,16,8,4,128).roll(1,2).reshape_as(q)
    scaled_t = t.reshape(1,16,8,4,128).roll(1,3).reshape_as(t)
    _, rotated_hist = model.cross_with_relative(q, rotated_t)
    _, common_hist = model.cross_with_relative(shifted_q, rotated_t)
    _, scaled_hist = model.cross_with_relative(q, scaled_t)
    expected = hist.reshape(1,16,4,8,7).roll(1,3).reshape_as(hist)
    rotation_shift_error = float((rotated_hist-expected).abs().max())
    common_shift_error = float((common_hist-hist).abs().max())
    if rotation_shift_error > 2e-5 or common_shift_error > 2e-5:
        raise AssertionError(f'relative rotation indexing mismatch {rotation_shift_error=} {common_shift_error=}')
    angle_hist_change = float((rotated_hist-hist).norm())
    scale_hist_change = float((scaled_hist-hist).norm())
    base = model.field_parameters_from_tokens(q,t)
    angle = model.field_parameters_from_tokens(q,rotated_t)
    scale = model.field_parameters_from_tokens(q,scaled_t)
    grid = original.base.unit_grid(32,32,1,device)
    base_grid = original.field.field_points(base,grid)
    angle_grid = original.field.field_points(angle,grid)
    scale_grid = original.field.field_points(scale,grid)
    angle_px = float((base_grid-angle_grid).norm(dim=-1).mean()*16)
    scale_px = float((base_grid-scale_grid).norm(dim=-1).mean()*16)
    (base.square().mean()).backward()
    grad = float(model.relative_projection.weight.grad.norm())
    if min(angle_hist_change,scale_hist_change,angle_px,scale_px,grad) < 1e-7:
        raise AssertionError('relative orientation/scale signal or its gradient did not reach the field')
    report = {'scope':'synthetic group-slot perturbation, not physical rotation or trained accuracy',
              'parameters':sum(p.numel() for p in model.parameters()),
              'explicit_content_max_abs_error':content_error,
              'explicit_histogram_max_abs_error':histogram_error,
              'template_rotation_relative_histogram_shift_error':rotation_shift_error,
              'common_rotation_shift_histogram_error':common_shift_error,
              'relative_histogram_l2_change_rotation':angle_hist_change,
              'relative_histogram_l2_change_scale':scale_hist_change,
              'field_mean_change_px_rotation':angle_px,'field_mean_change_px_scale':scale_px,
              'relative_projection_gradient_norm':grad,
              'note':'final layer was set to nonzero only for this disposable connectivity probe; real training starts with the existing identity field initialization'}
    out = original.base.ROOT/'build/topo_vector_calibration_round10/bq_tran_rsesf_relative_preflight.json'
    out.write_text(json.dumps(report,indent=2)+'\n',encoding='utf8')
    print(json.dumps(report),flush=True)


if __name__ == '__main__':
    main()
