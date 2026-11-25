#!/usr/bin/env python3
"""Reproducible, untrained integration/geometry audit; never launches training."""
from __future__ import annotations

import json
import math
from pathlib import Path

import torch
import torch.nn.functional as F

import topo_bq_rsesf_group_adapter as rg
import topo_bq_rsesf_author_adapter as author
import topo_bq_shared_field_cpu as bench
import topo_bq_simconv_reconstruct as sim
import topo_bq_tran_reconstruct as base
from topo_simconv_paper_audit import PaperEquationGeometry
from topo_simconv_reference import SimConv2d, identity_geometry

OUT = Path('build/topo_vector_calibration_round10/feature_integration_audit')


def rel(a, b):
    return float((a - b).norm() / b.norm().clamp_min(1e-8))


def rotate_group(x, k=-2):
    b, s, g, c = x.shape
    return x.reshape(b, s, 8, g//8, c).roll(k, dims=2).reshape_as(x)


def rotate_spatial(x, angle, scale=1.):
    c, s = math.cos(angle)/scale, math.sin(angle)/scale
    theta = torch.tensor([[[c, -s, 0.], [s, c, 0.]]], device=x.device, dtype=x.dtype)
    theta = theta.expand(x.shape[0], -1, -1)
    return F.grid_sample(x, F.affine_grid(theta, x.shape, align_corners=True), align_corners=True)


def audit_45_stages(model, glyph, grouped):
    # Author max-pooling uses even grids; both have substantial margins.
    pads = (17, 18, 17, 18) if isinstance(model, author.RSESFAuthorEncoderGroupField) else (18, 18, 18, 18)
    x = F.pad(glyph, pads)
    results = {}
    for degrees in (45, -45):
        angle = math.radians(degrees)
        def stem(img):
            if grouped:
                return model.stem(img)
            return F.silu(model.stem['norm'](model.stem['conv'](img, model.indicator(img))))
        def error(a, b):
            if grouped:
                batch, channels, groups, h, w = a.shape
                rotated = rotate_spatial(a.reshape(batch, channels*groups, h, w), angle)
                rotated = rotated.reshape(batch, channels, 8, groups//8, h, w).roll(-degrees//45, 2).reshape_as(a)
            else:
                rotated = rotate_spatial(a, angle)
            return rel(b[..., 2:-2, 2:-2], rotated[..., 2:-2, 2:-2])
        a, b = stem(x), stem(rotate_spatial(x, angle))
        values = {'stem': error(a, b)}
        for index, layer in enumerate(model.stages):
            if grouped:
                a, b = layer(a), layer(b)
            else:
                a, b = layer(a, model.indicator), layer(b, model.indicator)
            values[f'stage_{index}'] = error(a, b)
        results[str(degrees)] = values
    return {'angle_stage_errors': results, 'scope': f'one real glyph; {x.shape[-1]}px input; bilinear rotations; crop 2 feature pixels'}


def audit_45_structures(model, device, grouped):
    data = base.base.load_metadata(device)
    rows = []
    for name in sorted(data['split']['val'])[:4]:
        options = [data['rows'][i] for i in data['groups'][name]
                   if data['rows'][i]['resolution'] == '64'
                   and data['rows'][i]['variant'] == '0'
                   and abs(float(data['rows'][i]['angle'])) < 1e-6]
        x = torch.from_numpy(base.base.load_frame(str(data['corpus']/options[0]['image_path'])).copy()).to(device).float()[None, None]
        if x.shape[-2:] != (61, 61):
            raise AssertionError('unexpected native size in rotation audit')
        pads = (17, 18, 17, 18) if isinstance(model, author.RSESFAuthorEncoderGroupField) else (18, 18, 18, 18)
        x = F.pad(x, pads)
        a, b = model.encode(x), model.encode(rotate_spatial(x, math.pi/4))
        if grouped:
            batch, channels, groups, h, w = a.shape
            expected = rotate_spatial(a.reshape(batch, channels*groups, h, w), math.pi/4)
            expected = expected.reshape(batch, channels, 8, groups//8, h, w).roll(-1, 2).reshape_as(a)
        else:
            expected = rotate_spatial(a, math.pi/4)
        pos = model.field_position(rg.previous.base.unit_grid(4, 4, 1, device).flatten(1, 2))
        if grouped:
            t, tr = model.tokens(a)-pos[:, :, None, :], model.tokens(b)-pos[:, :, None, :]
            img = t.reshape(1, 4, 4, groups, 128).permute(0, 3, 4, 1, 2).reshape(1, groups*128, 4, 4)
            rot = rotate_spatial(img, math.pi/4).reshape(1, 8, groups//8, 128, 4, 4).roll(-1, 1).reshape(1, groups, 128, 4, 4)
            actual = tr.reshape(1, 4, 4, groups, 128).permute(0, 3, 4, 1, 2)
        else:
            t, tr = model.tokens(a)-pos, model.tokens(b)-pos
            img = t.reshape(1, 4, 4, 128).permute(0, 3, 1, 2)
            rot, actual = rotate_spatial(img, math.pi/4), tr.reshape(1, 4, 4, 128).permute(0, 3, 1, 2)
        rows.append({'structure': name, 'relative_error': rel(b[..., 2:-2, 2:-2], expected[..., 2:-2, 2:-2]),
                     'token_relative_error': rel(actual, rot)})
    return {'count': len(rows), 'mean_relative_error': sum(x['relative_error'] for x in rows)/len(rows),
            'mean_token_relative_error': sum(x['token_relative_error'] for x in rows)/len(rows),
            'selection': 'first 4 held-out structures, first 64-resolution original 0-degree case', 'rows': rows}


def audit_group_attention(model, device):
    torch.manual_seed(721)
    q = torch.randn(1, 16, model.groups, 128, device=device, requires_grad=True)
    t = torch.randn(1, 16, model.groups, 128, device=device, requires_grad=True)
    model.eval()
    with torch.no_grad():
        saved_bias = model.group_bias.clone()
        out = model.cross_group_tokens(q, t)
        shifted = model.cross_group_tokens(rotate_group(q), rotate_group(t))
        common_shift = rel(shifted, rotate_group(out))
        relative_shift = rel(model.cross_group_tokens(q, rotate_group(t)).mean(2), out.mean(2))
        model.group_bias.zero_()
        neutral = model.cross_group_tokens(q, t).mean(2)
        neutral_relative = rel(model.cross_group_tokens(q, rotate_group(t)).mean(2), neutral)
        model.group_bias.copy_(saved_bias)
    # The original head starts with zero output weights; use nonzero weights
    # only in this isolated test to inspect gradient connectivity.
    with torch.no_grad():
        model.field_head[-1].weight.normal_(0, .001)
    model.zero_grad(set_to_none=True)
    model.field_parameters_from_tokens(q, t).square().mean().backward()
    grads = {'attention': float(model.field_cross.in_proj_weight.grad.norm()),
             'relative_bias': float(model.group_bias.grad.norm()),
             'field_head': float(model.field_head[-1].weight.grad.norm()),
             'query_tokens': float(q.grad.norm()), 'template_tokens': float(t.grad.norm())}
    if common_shift > 1e-5 or relative_shift < 1e-5 or min(grads.values()) <= 0:
        raise AssertionError((common_shift, relative_shift, grads))
    return {'simultaneous_group_shift_relative_error': common_shift,
            'relative_group_shift_effect_at_initialized_bias': relative_shift,
            'relative_group_shift_effect_at_zero_bias': neutral_relative,
            'gradient_norms_test_head': grads,
            'limitation': 'tests group-index algebra only; not spatial or end-to-end field equivariance'}


def audit_rsesf(device, glyph):
    torch.manual_seed(113)
    model = rg.RSESFGroupField().to(device).eval()
    result = {'parameters': sum(p.numel() for p in model.parameters()),
              'baseline_parameters': sum(p.numel() for p in base.ReconstructionField().parameters())}
    result['group_attention'] = audit_group_attention(model, device)
    with torch.inference_mode():
        result['rotation_45'] = audit_45_stages(model, glyph, grouped=True)
        result['rotation_45_structures'] = audit_45_structures(model, device, grouped=True)
        # Odd 65 pixels align all three stride-2 grids under 90-degree rotation.
        x = F.pad(glyph, (2, 2, 2, 2))
        f = model.encode(x)
        fr = model.encode(torch.rot90(x, 1, (-2, -1)))
        b, c, g, h, w = f.shape
        expected = torch.rot90(f, 1, (-2, -1)).reshape(b, c, 8, 2, h, w).roll(-2, 2).reshape_as(f)
        result['encoder_90_relative_error_65px'] = rel(fr, expected)
        # Remove the fixed spatial embedding when measuring the group adapter.
        pos = model.field_position(rg.previous.base.unit_grid(4, 4, b, device).flatten(1, 2))[:, :, None, :]
        tq, tr = model.tokens(f) - pos, model.tokens(fr) - pos
        tq_grid = tq.reshape(b, 4, 4, 16, 128).permute(0, 3, 4, 1, 2)
        exp_tokens = torch.rot90(tq_grid, 1, (-2, -1)).permute(0, 3, 4, 1, 2).reshape_as(tq)
        result['adapter_90_relative_error_65px'] = rel(tr, rotate_group(exp_tokens))
        # At 2x, compare adjacent scale bands after aligning corresponding
        # pixel centers; a learned sigma continuum is not exact by construction.
        fs = model.encode(F.interpolate(x, size=(129, 129), mode='bilinear', align_corners=True))
        ref = f.reshape(b, c, 8, 2, h, w)[:, :, :, 0, 2:-2, 2:-2]
        enlarged = fs.reshape(b, c, 8, 2, fs.shape[-2], fs.shape[-1])[:, :, :, 1, ::2, ::2][..., 2:-2, 2:-2]
        factor = (ref * enlarged).sum() / enlarged.square().sum().clamp_min(1e-8)
        result['scale2_adjacent_band_relative_error'] = rel(enlarged * factor, ref)
        result['scale2_fitted_amplitude'] = float(factor)
        target = torch.rand(1, 1, 32, 32, device=device)
        cached = model.tokens(model.encode(target))
        shapes = {}
        for side in (32, 61, 125):
            query = torch.rand(1, 1, side, side, device=device)
            q = model.tokens(model.encode(query))
            direct = model.field_parameters(query, target)
            cache = model.field_parameters_from_tokens(q, cached)
            output, params = model(query, target)
            shapes[str(side)] = {'query_tokens': list(q.shape), 'template_tokens': list(cached.shape),
                                 'field': list(params.shape), 'warp': list(output.shape),
                                 'cached_max_abs_error': float((direct-cache).abs().max())}
        result['variable_sizes_and_cache'] = shapes
    return result


def audit_rsesf_author(device, glyph):
    torch.manual_seed(113)
    model = author.RSESFAuthorEncoderGroupField().to(device).eval()
    result = {'parameters': sum(p.numel() for p in model.parameters()),
              'baseline_parameters': sum(p.numel() for p in base.ReconstructionField().parameters()),
              'author_scope': 'published DoubleConv/Down first four encoder levels, four scales; width 24; task-specific attention',
              'group_attention': audit_group_attention(model, device)}
    with torch.inference_mode():
        result['rotation_45'] = audit_45_stages(model, glyph, grouped=True)
        result['rotation_45_structures'] = audit_45_structures(model, device, grouped=True)
        x = F.pad(glyph, (1, 2, 1, 2))  # even dimensions align 3 levels of max-pooling
        f = model.encode(x)
        fr = model.encode(torch.rot90(x, 1, (-2, -1)))
        b, c, g, h, w = f.shape
        expected = torch.rot90(f, 1, (-2, -1)).reshape(b, c, 8, 4, h, w).roll(-2, 2).reshape_as(f)
        result['encoder_90_relative_error_64px'] = rel(fr, expected)
        pos = model.field_position(rg.previous.base.unit_grid(4, 4, b, device).flatten(1, 2))[:, :, None, :]
        tq, tr = model.tokens(f) - pos, model.tokens(fr) - pos
        tq_grid = tq.reshape(b, 4, 4, model.groups, 128).permute(0, 3, 4, 1, 2)
        exp_tokens = torch.rot90(tq_grid, 1, (-2, -1)).permute(0, 3, 4, 1, 2).reshape_as(tq)
        result['adapter_90_relative_error_64px'] = rel(tr, rotate_group(exp_tokens))
        # 45-degree comparison is necessarily approximate on a square grid.
        x96 = F.pad(glyph, (17, 18, 17, 18))
        f96 = model.encode(x96)
        f45 = model.encode(rotate_spatial(x96, math.pi/4))
        t96, t45 = model.tokens(f96)-pos, model.tokens(f45)-pos
        token_image = t96.reshape(b, 4, 4, model.groups*128).permute(0, 3, 1, 2)
        token_rot = rotate_spatial(token_image, math.pi/4).reshape(b, 8, 4, 128, 4, 4)
        token_rot = token_rot.roll(-1, 1).reshape(b, model.groups, 128, 4, 4)
        token_actual = t45.reshape(b, 4, 4, model.groups, 128).permute(0, 3, 4, 1, 2)
        result['adapter_45_relative_error_one_glyph'] = {
            'whole_grid': rel(token_actual, token_rot),
            'center_2x2': rel(token_actual[..., 1:-1, 1:-1], token_rot[..., 1:-1, 1:-1])}
        scaled = model.encode(rotate_spatial(x96, 0., scale=1.4))
        _, channels, _, hh, ww = f96.shape
        ordinary = f96.reshape(b, channels, 8, 4, hh, ww)
        enlarged = scaled.reshape_as(ordinary)
        scale_comparisons = []
        for source, dest in ((0, 1), (1, 2), (2, 3)):
            expected = ordinary[:, :, :, source].reshape(b, channels*8, hh, ww)
            expected = rotate_spatial(expected, 0., scale=1.4).reshape(b, channels, 8, hh, ww)[..., 2:-2, 2:-2]
            observed = enlarged[:, :, :, dest, ..., 2:-2, 2:-2]
            amplitude = (expected*observed).sum()/observed.square().sum().clamp_min(1e-8)
            scale_comparisons.append({'source_band': source, 'target_band': dest,
                'raw_relative_error': rel(expected, observed), 'best_amplitude_relative_error': rel(expected, observed*amplitude)})
        result['scale14_adjacent_bands_one_glyph'] = {
            'comparisons': scale_comparisons,
            'limitation': 'diagnostic only; adjacent discrete sigma bands are not exact 1.4x transforms'}
        target = torch.rand(1, 1, 32, 32, device=device)
        cached = model.tokens(model.encode(target))
        shapes = {}
        for side in (32, 61, 125):
            qimage = torch.rand(1, 1, side, side, device=device)
            q = model.tokens(model.encode(qimage))
            direct = model.field_parameters(qimage, target)
            cache = model.field_parameters_from_tokens(q, cached)
            output, params = model(qimage, target)
            shapes[str(side)] = {'query_tokens': list(q.shape), 'template_tokens': list(cached.shape),
                                 'field': list(params.shape), 'warp': list(output.shape),
                                 'cached_max_abs_error': float((direct-cache).abs().max())}
        result['variable_sizes_and_cache'] = shapes
    # Probe the real encoder->attention->field backward path in training mode.
    # No optimizer step is taken; the test head is deliberately nonzero.
    model.train()
    model.zero_grad(set_to_none=True)
    query = torch.rand(2, 1, 61, 61, device=device, requires_grad=True)
    template = torch.rand(2, 1, 32, 32, device=device, requires_grad=True)
    loss_scale = 4096.
    with torch.autocast(device_type=device.type, dtype=torch.float16, enabled=device.type == 'cuda'):
        qt = model.tokens(model.encode(query))
        tt = model.tokens(model.encode(template))
        loss = model.field_parameters_from_tokens(qt, tt).float().square().mean()
    (loss*loss_scale).backward()
    probes = {'query_image': query.grad, 'template_image': template.grad,
              'encoder': next(model.stem.parameters()).grad,
              'attention': model.field_cross.in_proj_weight.grad, 'group_bias': model.group_bias.grad,
              'field_head': model.field_head[-1].weight.grad}
    result['train_mode_backward_probe'] = {name: {'finite': bool(torch.isfinite(grad).all()),
        'unscaled_norm': float(grad.float().norm()/loss_scale)} for name, grad in probes.items()}
    if any(not item['finite'] or item['unscaled_norm'] <= 0 for item in result['train_mode_backward_probe'].values()):
        raise AssertionError('author encoder->attention->field backward path is not finite/nonzero')
    return result


def audit_paper_formula(geometry, device):
    torch.manual_seed(83)
    x = torch.randn(1, 1, 17, 17, device=device)
    _, _, responses, scores = geometry.components(x)
    patch = x[0, 0, 4:13, 4:13].reshape(-1)
    patch = patch - patch.mean()
    direct = geometry.basis[:, 0].reshape(geometry.basis.shape[0], -1) @ patch / patch.norm()
    direct_scores = geometry.phases @ direct
    return {'ncc_max_abs_error_vs_direct_patch': float((responses[0, :, 8, 8]-direct).abs().max()),
            'argmax_scores_max_abs_error_vs_direct_patch': float((scores[0, :, 8, 8]-direct_scores).abs().max()),
            'limitation': 'verifies printed NCC and search under chosen finite support/reference; not author implementation'}


def audit_simconv(device, glyph):
    torch.manual_seed(113)
    model = sim.SimConvField().to(device).eval()
    model.indicator = PaperEquationGeometry().to(device)
    # The original head is initialized to a constant field; use nonzero
    # weights in this audit so cache and gradient tests are non-vacuous.
    with torch.no_grad():
        model.field_head[-1].weight.normal_(0, .001)
    result = {'parameters': sum(p.numel() for p in model.parameters()),
              'paper_formula': audit_paper_formula(model.indicator, device)}
    x = F.pad(glyph, (2, 2, 2, 2))
    xr = torch.rot90(x, 1, (-2, -1))
    xs = F.interpolate(x, size=(129, 129), mode='bilinear', align_corners=True)
    with torch.inference_mode():
        result['rotation_45'] = audit_45_stages(model, glyph, grouped=False)
        result['rotation_45_structures'] = audit_45_structures(model, device, grouped=False)
        # Give SimConv the correct scale matrices directly. This isolates its
        # sampler from the estimated Fourier-Argand indicator.
        op = SimConv2d(1, 4).to(device).eval()
        original_frame = identity_geometry(x)
        scaled_frame = identity_geometry(xs)
        scaled_frame[:, 0] = 2.
        original_output = op(x, original_frame)
        scaled_output = op(xs, scaled_frame)[..., ::2, ::2]
        result['known_geometry_scale2_relative_error'] = rel(
            scaled_output[..., 2:-2, 2:-2], original_output[..., 2:-2, 2:-2])
        a, ar, a2 = model.encode(x), model.encode(xr), model.encode(xs)
        result['encoder_90_relative_error_interior'] = rel(ar[..., 2:-2, 2:-2], torch.rot90(a, 1, (-2, -1))[..., 2:-2, 2:-2])
        result['encoder_scale2_relative_error_interior'] = rel(a2[..., ::2, ::2][..., 2:-2, 2:-2], a[..., 2:-2, 2:-2])
        g = model.indicator(x)
        g2 = model.indicator(xs)[..., ::2, ::2]
        interior = x[..., 8:-8, 8:-8] > .02
        # Only count foreground. Largest-scale saturation is reported separately
        # and not excluded merely to make the scale score appear better.
        s, s2 = g[:, :1, 8:-8, 8:-8][interior], g2[:, :1, 8:-8, 8:-8][interior]
        result['foreground_scale_indicator'] = {'pixels': int(s.numel()),
            'scale2_mean_abs_error': float((s2 - 2*s).abs().mean()),
            'base_at_max_fraction': float((s >= 2).float().mean()),
            'scaled_at_max_fraction': float((s2 >= 2).float().mean())}
        target = torch.rand(1, 1, 32, 32, device=device)
        template = model.tokens(model.encode(target))
        shapes = {}
        for side in (32, 61, 125):
            qimage = torch.rand(1, 1, side, side, device=device)
            q = model.tokens(model.encode(qimage))
            direct = model.field_parameters(qimage, target)
            cross, _ = model.field_cross(q, template, template, need_weights=False)
            cached = model.field_head(torch.cat((q, cross), dim=-1).flatten(1))
            output, params = model(qimage, target)
            shapes[str(side)] = {'query_tokens': list(q.shape), 'template_tokens': list(template.shape),
                                 'field': list(params.shape), 'warp': list(output.shape),
                                 'cached_max_abs_error': float((direct-cached).abs().max())}
        result['variable_sizes_and_cache'] = shapes
    q = torch.rand(1, 1, 32, 32, device=device, requires_grad=True)
    t = torch.rand(1, 1, 32, 32, device=device, requires_grad=True)
    model.zero_grad(set_to_none=True)
    model.field_parameters(q, t).square().mean().backward()
    result['gradient_norms_test_head'] = {'query_image': float(q.grad.norm()),
        'template_image': float(t.grad.norm()), 'attention': float(model.field_cross.in_proj_weight.grad.norm()),
        'stem_weights': float(model.stem['conv'].weight.grad.norm())}
    if min(result['gradient_norms_test_head'].values()) <= 0:
        raise AssertionError('no gradient through one of the integration paths')
    return result


def audit_indicator_structures(device):
    """Check saturation on one 64-resolution 0-degree case per structure."""
    data = base.base.load_metadata(device)
    indicator = PaperEquationGeometry().to(device).eval()
    rows = []
    with torch.inference_mode():
        for name in sorted(data['split']['val'])[:16]:
            options = [data['rows'][i] for i in data['groups'][name]
                       if data['rows'][i]['resolution'] == '64'
                       and data['rows'][i]['variant'] == '0'
                       and abs(float(data['rows'][i]['angle'])) < 1e-6]
            if not options:
                raise AssertionError(f'no original 64-resolution 0-degree case for {name}')
            path = data['corpus'] / options[0]['image_path']
            x = torch.from_numpy(base.base.load_frame(str(path)).copy()).to(device).float()[None, None]
            scaled = F.interpolate(x, size=(2*x.shape[-2]-1, 2*x.shape[-1]-1),
                                   mode='bilinear', align_corners=True)
            g, g2 = indicator(x), indicator(scaled)[..., ::2, ::2]
            mask = x[..., 8:-8, 8:-8] > .02
            a = g[:, :1, 8:-8, 8:-8][mask]
            b = g2[:, :1, 8:-8, 8:-8][mask]
            if not a.numel():
                raise AssertionError(f'no foreground in {name}')
            rows.append({'structure': name, 'side': x.shape[-1], 'foreground': int(a.numel()),
                         'at_max': float((a >= 2).float().mean()),
                         'scale2_mae': float((b-2*a).abs().mean())})
    return {'count': len(rows), 'selection': 'first 16 held-out structures, first 64-resolution original 0-degree case',
            'mean_at_max_fraction': sum(r['at_max'] for r in rows)/len(rows),
            'mean_scale2_mae': sum(r['scale2_mae'] for r in rows)/len(rows), 'rows': rows}


def main():
    torch.set_num_threads(4)
    device = torch.device('cuda' if torch.cuda.is_available() else 'cpu')
    inputs, _ = bench.sample_inputs()
    glyph = torch.from_numpy(inputs[61]).to(device)
    results = {'device': str(device), 'scope': 'untrained models; no training; sample counts recorded per diagnostic',
               'rsesf': audit_rsesf(device, glyph)}
    print(json.dumps({'stage': 'rsesf', 'result': results['rsesf']}), flush=True)
    results['rsesf_author'] = audit_rsesf_author(device, glyph)
    print(json.dumps({'stage': 'rsesf_author', 'result': results['rsesf_author']}), flush=True)
    results['simconv'] = audit_simconv(device, glyph)
    results['simconv']['indicator_16_structures'] = audit_indicator_structures(device)
    print(json.dumps({'stage': 'simconv', 'result': results['simconv']}), flush=True)
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / 'AUDIT.json').write_text(json.dumps(results, indent=2), encoding='utf8')


if __name__ == '__main__':
    main()
