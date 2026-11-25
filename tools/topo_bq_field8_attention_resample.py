#!/usr/bin/env python3
"""Native-size steerable features read by fixed 8x8 learned attention queries.

One shared input/template encoder supplies cacheable spatial tokens. Global
self-attention, input/template cross-attention, and one invertible field reuse
the previous positive-pair reconstruction/angle training protocol.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import time

import numpy as np
import onnxruntime as ort
import torch
import torch.nn as nn
import torch.nn.functional as F

import topo_bq_shared_field_global_reconstruct as prior
from topo_pm45_local_steerable import LocalSteerableBranch

previous = prior.previous
base = previous.base
shared = previous.shared
OUT = base.ROOT/'build/topo_vector_calibration_round10/bq_field8_attention_resample'
ANGLE_CHECKPOINT = base.ROOT/'build/topo_vector_calibration_round8/angle360_spatial_moments/ANGLE360_MOMENTS.pt'


class AttentionResampleField(prior.GlobalFieldReconstruction):
    architecture_name = 'steerable_shared_field_8x8_attention_resample'
    experiment_config = {
        'feature_extractor':'pretrained angle-model 7x7 steerable convolution, shared by input/template',
        'token_resampling':'64 learned spatial queries attend to all native resolution feature pixels',
        'position':'normalized 2-D position embeddings on output queries and input feature pixels',
        'global_context':'one shared 8x8 self-attention after resampling',
        'template_cache':'resampled contextualized tokens and pair-attention K/V are cacheable',
        'from_scratch':False,
        'initialization':'steerable convolution from angle-only checkpoint; attention and field predictor from scratch',
        'pretrained_angle_readout_reused':False,
        'extra_angle_head':False, 'confidence_head':False,
    }

    def __init__(self):
        super().__init__()
        # The old 8x8 predictor's mixed 32-channel stem is replaced, not run
        # in parallel. The trained angle model's 64 directional channels stay
        # intact through the new attention-based spatial reader.
        del self.stem, self.stage0, self.field_project
        self.local = LocalSteerableBranch()
        payload = torch.load(ANGLE_CHECKPOINT, map_location='cpu', weights_only=False)
        weights = {k[len('local.'):]:v for k,v in payload['model'].items() if k.startswith('local.')}
        self.local.load_state_dict(weights, strict=True)
        self.read_queries = nn.Parameter(torch.randn(64,64)*.02)
        self.read_attention = nn.MultiheadAttention(64,4,batch_first=True)
        self.read_norm = nn.LayerNorm(64)
        self.experiment_config = {**type(self).experiment_config,
            'angle_feature_checkpoint':str(ANGLE_CHECKPOINT),
            'angle_feature_checkpoint_sha256':hashlib.sha256(ANGLE_CHECKPOINT.read_bytes()).hexdigest(),
            'angle_feature_checkpoint_best_step':int(payload['best_step'])}

    def response(self, image):
        kernels=torch.einsum('fb,obij->foij',self.local.coefficients,self.local.basis).reshape(64,1,7,7)
        return F.silu(self.local.norm(F.conv2d(image,kernels,padding=3)))

    def tokens(self,image):
        response=self.response(image)
        b,_,h,w=response.shape
        source=response.flatten(2).transpose(1,2)
        source=source+self.field_position(base.unit_grid(h,w,1,image.device).flatten(1,2))
        anchor=self.read_queries[None]+self.field_position(base.unit_grid(8,8,1,image.device).flatten(1,2))
        anchor=anchor.expand(b,-1,-1)
        fused,_=self.read_attention(anchor,source,source,need_weights=False)
        return self.contextualize(self.read_norm(anchor+fused))


class InputEncoder(nn.Module):
    def __init__(self,model):
        super().__init__()
        self.model=model
    def forward(self,image):
        return self.model.tokens(image)


def benchmark():
    torch.set_num_threads(4)
    base.previous.seed_everything(base.SEED)
    torch.backends.mha.set_fastpath_enabled(False)
    OUT.mkdir(parents=True,exist_ok=True)
    model=AttentionResampleField().eval()
    queries,_=shared.sample_inputs()
    results={}
    for side in (32,61,125):
        module=InputEncoder(model).eval()
        q=torch.from_numpy(queries[side])
        path=OUT/f'input_encoder_{side}.onnx'
        torch.onnx.export(module,(q,),str(path),input_names=['image'],output_names=['tokens'],
                          opset_version=17,do_constant_folding=True,dynamo=False)
        options=shared.ort_options(4)
        options.add_session_config_entry('session.intra_op.allow_spinning','0')
        sess=ort.InferenceSession(str(path),sess_options=options,providers=['CPUExecutionProvider'])
        with torch.inference_mode():
            expected=module(q).numpy()
        actual=sess.run(None,{'image':queries[side]})[0]
        error=float(np.max(np.abs(expected-actual)))
        if error>1e-3:raise AssertionError(f'ONNX parity error {side}: {error}')
        timings=shared.timing(lambda:sess.run(None,{'image':queries[side]}),30,warmup=5)
        results[str(side)]={'timing':timings,'parity_max_abs':error,
                            'attention_logits_per_input':4*64*side*side,
                            'attention_logits_float32_mib':4*4*64*side*side/2**20}
        print(json.dumps({'side':side,**results[str(side)]}),flush=True)
    report={'scope':'one input only: steerable conv + attention resampling + token self-attention; no template encoding, cross-match, warp, raster prep or Java overhead',
            'template_token_context_and_kv':'precomputed and cacheable',
            'onnx':'CPU execution provider, BASIC_OPT, 4 threads, idle session spinning disabled; static side per graph',
            'results':results}
    (OUT/'CPU_INPUT_BENCHMARK.json').write_text(json.dumps(report,indent=2)+'\n',encoding='utf8')


def preflight(device):
    torch.set_num_threads(1)
    base.previous.seed_everything(base.SEED)
    data=previous.reconstruction.prepare(base.load_metadata(device),device)
    model=AttentionResampleField().to(device)
    items=previous.reconstruction.sample_queries(data,0)
    chunks=previous.batching.split_batches(data,items)
    if len(items)!=256 or max(len(c) for _,c in chunks)<=16:raise AssertionError('effective batch/parallelism mismatch')
    small=next(c[:2] for _,c in chunks if len(c)>=2)
    q,_,t,_=previous.reconstruction.make_batch(data,small,device)
    model.eval()
    qtokens=model.tokens(q);ttokens=model.tokens(t)
    if qtokens.shape!=(len(small),64,64) or ttokens.shape!=(len(small),64,64):raise AssertionError('fixed output shape mismatch')
    # For the historical 32x32 view, verify exact use of the old direction filters.
    with torch.no_grad():
        old_map=model.local.feature_map(t)
        new_map=F.avg_pool2d(model.response(t),4,4).reshape_as(old_map)
        old_filter_error=float((new_map-old_map).abs().max())
    if old_filter_error>1e-6:raise AssertionError(f'old filter mismatch {old_filter_error}')
    dice,geometry,regularizer,angle=previous.losses(model,data,small,device)
    weights=(model.read_attention.in_proj_weight,model.local.coefficients,model.field_head[-1].weight)
    grads=torch.autograd.grad(angle,weights,retain_graph=True)
    if any(not torch.isfinite(g).all() or float(g.norm())<=0 for g in grads):
        raise AssertionError('angle supervision does not reach reader, convolution and field')
    g=torch.autograd.grad(dice+geometry,model.read_attention.in_proj_weight)[0]
    if not torch.isfinite(g).all() or float(g.norm())<=0:raise AssertionError('reconstruction does not reach reader')
    opt=torch.optim.AdamW(model.parameters(),lr=base.previous.BQ_LR,weight_decay=base.previous.BQ_WD)
    scaler=torch.amp.GradScaler('cuda',enabled=device.type=='cuda')
    if device.type=='cuda':torch.cuda.reset_peak_memory_stats()
    start=time.time();metrics=previous.do_step(model,data,items,opt,scaler,device)
    if device.type=='cuda':torch.cuda.synchronize()
    print(json.dumps({'old_32px_filter_max_error':old_filter_error,
       'angle_grad_attention':float(grads[0].norm()),'angle_grad_filter':float(grads[1].norm()),
       'angle_grad_field':float(grads[2].norm()),'reconstruction_grad_attention':float(g.norm()),
       'full_step':metrics,'peak_gib':torch.cuda.max_memory_allocated()/2**30 if device.type=='cuda' else None,
       'seconds':round(time.time()-start,2)}),flush=True)


def main():
    p=argparse.ArgumentParser();p.add_argument('--device',default='cuda');p.add_argument('--max-steps',type=int,default=400)
    p.add_argument('--benchmark',action='store_true');p.add_argument('--preflight',action='store_true');args=p.parse_args()
    if args.benchmark:benchmark()
    elif args.preflight:preflight(torch.device(args.device))
    else:
        previous.OUT=OUT
        previous.SharedFieldReconstruction=AttentionResampleField
        previous.train(args)


if __name__=='__main__':main()
