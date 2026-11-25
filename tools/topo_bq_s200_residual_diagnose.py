#!/usr/bin/env python3
"""Audit whether the added readout actually affects trained S200 predictions."""
import collections
import json

import numpy as np
import torch
import torch.nn.functional as F

import topo_bq_s200_capacity as cap
import topo_bq_s200_residual_readout as residual
import topo_bq_tran_quadrant_equal_data as quad
import topo_bq_tran_reconstruct as rec


def calc(model,q,t):
    out,params=model(q,t)
    dice=rec.reconstruction_scores(out,t)[0]
    return dice,params


def main():
    torch.set_num_threads(1);device=torch.device('cuda')
    data,audit=cap.load_s200(device)
    rng=np.random.default_rng(cap.SEED+1)
    train=[int(i) for n in sorted(data['split']['train']) for i in rng.choice(data['groups'][n],4,replace=False)]
    items=[(i,[data['name_index'][data['rows'][i]['structure']]]) for i in train]
    model=residual.make_model(residual.ARM,device)
    checkpoint=torch.load(cap.OUT/residual.ARM/'BEST.pt',map_location='cpu',weights_only=False)
    model.load_state_dict(checkpoint['model'],strict=True);model.eval()
    layer=model.field_head[2].linear
    weight=layer.weight.detach().clone();bias=layer.bias.detach().clone()
    mags=[];scores=[];diffs=[]
    def hook(module,args,output):
        x=args[0];delta=output-x
        mags.append((x.float().square().sum().item(),delta.float().square().sum().item(),x.numel()))
    handle=model.field_head[2].register_forward_hook(hook)
    with torch.no_grad():
        for _,part in cap.batching.split_batches(data,items):
            q,_,t,_=rec.make_batch(data,part,device)
            a,pa=calc(model,q,t)
            handle.remove()
            layer.weight.zero_();layer.bias.zero_()
            b,pb=calc(model,q,t)
            layer.weight.copy_(weight);layer.bias.copy_(bias)
            handle=model.field_head[2].register_forward_hook(hook)
            scores.extend(zip(a.cpu().tolist(),b.cpu().tolist()))
            diffs.extend((pa-pb).abs().mean(1).cpu().tolist())
    handle.remove()
    pairs=np.array(scores);changes=pairs[:,0]-pairs[:,1]
    buckets=quad.build_buckets(data)
    exposures=collections.Counter(i for step in range(cap.STEPS) for i,_ in quad.sample_queries(data,buckets,step))
    expected=[i for n in data['split']['train'] for i in data['groups'][n]]
    lr=np.array([cap.learning_rate(i) for i in range(cap.STEPS)])
    report={'checkpoint_step':checkpoint['step'],'train_sample':len(train),
        'residual_weight_norm':float(weight.norm()),'residual_bias_norm':float(bias.norm()),
        'hidden_rms':float((sum(x[0] for x in mags)/sum(x[2] for x in mags))**.5),
        'residual_rms':float((sum(x[1] for x in mags)/sum(x[2] for x in mags))**.5),
        'dice_with_residual':float(pairs[:,0].mean()),'dice_residual_zeroed':float(pairs[:,1].mean()),
        'delta_dice_mean':float(changes.mean()),'delta_dice_mean_abs':float(np.abs(changes).mean()),
        'cases_helped':int((changes>1e-6).sum()),'cases_harmed':int((changes< -1e-6).sum()),
        'param_mean_abs_delta':float(np.mean(diffs)),
        'training':{'unique_cases':len(exposures),'corpus_cases':len(expected),
            'examples_presented':int(sum(exposures.values())),
            'presentation_count_quantiles':np.quantile([exposures[i] for i in expected],[0,.1,.5,.9,1]).tolist(),
            'lr_sum_first400':float(lr[:400].sum()),'lr_sum_last200':float(lr[400:].sum()),
            'lr_start_400':float(lr[400]),'lr_step500':float(lr[500]),'lr_step599':float(lr[599])}}
    (cap.OUT/residual.ARM/'RESIDUAL_AUDIT.json').write_text(json.dumps(report,indent=2),encoding='utf8')
    print(json.dumps(report,indent=2),flush=True)


if __name__=='__main__':main()
