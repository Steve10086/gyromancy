#!/usr/bin/env python3
"""Four cached right-angle template views for the pretrained 4x4 field.

Only the correct template is supplied in this reconstruction experiment. The
frozen encoder/field generate four reconstruction-quality labels and field
hidden vectors. A separate confidence head is fitted on training structures;
validation structures are never used for fitting or hyperparameter selection.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import time

import numpy as np
import torch
import torch.nn as nn
import torch.nn.functional as F

import topo_bq_tran_reconstruct as original


ROOT = original.base.ROOT/'build/topo_vector_calibration_round10'
OUT = ROOT/'bq_tran_four_rotated_templates'
WEIGHTS = ROOT/'bq_tran_reconstruct/BEST.pt'
SEED = original.base.SEED


def setup(device):
    torch.set_num_threads(1)
    original.base.previous.seed_everything(SEED)
    data = original.prepare(original.base.load_metadata(device),device)
    model = original.ReconstructionField().to(device).eval()
    payload = torch.load(WEIGHTS,map_location=device,weights_only=False)
    model.load_state_dict(payload['model'],strict=True)
    templates = data['target_masks'].float()
    with torch.inference_mode():
        tokens = []
        for k in range(4):
            rotated = torch.rot90(templates,k,(-2,-1))
            tokens.append(torch.cat([model.tokens(model.encode(rotated[i:i+64]))
                                     for i in range(0,len(templates),64)]))
        tokens = torch.stack(tokens,dim=1)
    return data,model,tokens,payload


def candidates(model,q,target,template_tokens):
    """Encode q once and compare against four cached 90-degree template views."""
    count = len(q)
    qtokens = model.tokens(model.encode(q))
    unit = original.base.unit_grid(32,32,count,q.device)
    all_hidden,all_dice,all_iou,all_params = [],[],[],[]
    for k in range(4):
        attend,_ = model.field_cross(qtokens,template_tokens[:,k],template_tokens[:,k],need_weights=False)
        hidden = model.field_head[1](model.field_head[0](torch.cat((qtokens,attend),dim=-1).flatten(1)))
        params = model.field_head[2](hidden)
        grid = original.field.field_points(params,unit)
        # Rotating the coordinate grid returns the result to canonical target
        # coordinates with one interpolation of the native input.
        grid = torch.rot90(grid,-k,(1,2))
        warped = F.grid_sample(q,grid,mode='bilinear',padding_mode='zeros',align_corners=False)
        dice,_,iou = original.reconstruction_scores(warped,target)
        all_hidden.append(hidden); all_dice.append(dice); all_iou.append(iou); all_params.append(params)
    return (torch.stack(all_hidden,1),torch.stack(all_dice,1),torch.stack(all_iou,1),
            torch.stack(all_params,1))


def preflight(device):
    data,model,cache,_ = setup(device)
    indices = original.base.previous.select_indices(data,'val')[:12]
    items = [(int(i),[data['name_index'][data['rows'][int(i)]['structure']]]) for i in indices]
    errors = {'baseline_dice':[], 'baseline_params':[], 'cached_tokens':[], 'grid_composition':[],
              'single_selected_warp':[]}
    with torch.inference_mode():
        for _,chunk in original.batching.split_batches(data,items):
            q,_,target,_ = original.make_batch(data,chunk,device)
            ids = torch.tensor([ids[0] for _,ids in chunk],device=device)
            hidden,dice,_,params = candidates(model,q,target,cache[ids])
            direct, direct_params = model(q,target)
            direct_dice = original.reconstruction_scores(direct,target)[0]
            errors['baseline_dice'].append(float((dice[:,0]-direct_dice).abs().max()))
            errors['baseline_params'].append(float((params[:,0]-direct_params).abs().max()))
            outputs = []
            for k in range(4):
                view = torch.rot90(target,k,(-2,-1))
                expected_token = model.tokens(model.encode(view))
                errors['cached_tokens'].append(float((cache[ids,k]-expected_token).abs().max()))
                grid = original.field.field_points(params[:,k],original.base.unit_grid(32,32,len(q),device))
                rotated_output = F.grid_sample(q,grid,mode='bilinear',padding_mode='zeros',align_corners=False)
                canonical_output = F.grid_sample(q,torch.rot90(grid,-k,(1,2)),mode='bilinear',padding_mode='zeros',align_corners=False)
                outputs.append(canonical_output)
                errors['grid_composition'].append(float((canonical_output-torch.rot90(rotated_output,-k,(-2,-1))).abs().max()))
            choices = torch.arange(len(q),device=device)%4
            unit = original.base.unit_grid(32,32,len(q),device)
            candidates_unit = torch.stack([torch.rot90(unit,-k,(1,2)) for k in range(4)],dim=1)
            selected_unit = candidates_unit[torch.arange(len(q),device=device),choices]
            selected_params = params[torch.arange(len(q),device=device),choices]
            selected_grid = original.field.field_points(selected_params,selected_unit)
            selected_output = F.grid_sample(q,selected_grid,mode='bilinear',padding_mode='zeros',align_corners=False)
            expected_output = torch.stack(outputs,1)[torch.arange(len(q),device=device),choices]
            errors['single_selected_warp'].append(float((selected_output-expected_output).abs().max()))
    errors = {key:max(value) for key,value in errors.items()}
    # CUDA convolution accumulation may differ with template batch size; the
    # score itself remains checked at a much tighter tolerance than the tokens.
    if errors['baseline_dice']>5e-5 or errors['baseline_params']>1e-3 or errors['cached_tokens']>1e-3 or errors['grid_composition']>1e-6 or errors['single_selected_warp']>1e-6:
        raise AssertionError(f'cached tokens, baseline, or 90-degree grid composition mismatch: {errors}')
    print(json.dumps({'preflight':'passed','cases':len(indices),'max_absolute_errors':errors,
                      'angles':[0,90,180,270], 'input_encoder_passes':1}),flush=True)


def extract(device,split):
    OUT.mkdir(parents=True,exist_ok=True)
    path = OUT/f'{split.upper()}_FEATURES.npz'
    if path.exists():
        raise FileExistsError(path)
    data,model,cache,payload = setup(device)
    indices = original.base.previous.select_indices(data,split)
    items = [(int(i),[data['name_index'][data['rows'][int(i)]['structure']]]) for i in indices]
    packed = []
    start = time.monotonic()
    with torch.inference_mode():
        for _,chunk in original.batching.split_batches(data,items):
            q,_,target,_ = original.make_batch(data,chunk,device)
            ids = torch.tensor([ids[0] for _,ids in chunk],device=device)
            hidden,dice,iou,params = candidates(model,q,target,cache[ids])
            packed.append((np.asarray([i for i,_ in chunk],dtype=np.int32),
                           hidden.cpu().numpy(),dice.cpu().numpy(),iou.cpu().numpy(),
                           params[:,:,:2].cpu().numpy()))
            done = sum(len(x[0]) for x in packed)
            if done//2048 != (done-len(chunk))//2048 or done==len(items):
                print(json.dumps({'split':split,'cases_done':done,'total':len(items),
                                  'elapsed_s':round(time.monotonic()-start,1)}),flush=True)
    index,features,dice,iou,rot = (np.concatenate([part[i] for part in packed]) for i in range(5))
    np.savez_compressed(path,index=index,features=features,dice=dice,iou=iou,rotation_vector=rot)
    info = summarize(data,index,dice,iou)
    info.update({'split':split,'checkpoint':str(WEIGHTS),'checkpoint_step':payload['step'],
                 'cases':len(index),'elapsed_seconds':time.monotonic()-start,
                 'manifest_sha256':hashlib.sha256((data['corpus']/'manifest.tsv').read_bytes()).hexdigest(),
                 'interpretation':'positive template given; best candidate uses per-case target overlap and is a reconstruction upper bound, not template classification'})
    (OUT/f'{split.upper()}_ORACLE.json').write_text(json.dumps(info,indent=2)+'\n',encoding='utf8')
    print(json.dumps({'complete':split,'oracle':info['all']}),flush=True)


def summarize(data,index,dice,iou,choice=None):
    rows = [data['rows'][int(i)] for i in index]
    angle = np.asarray([float(r['angle'])%360 for r in rows])
    variant = np.asarray([int(r['variant']) for r in rows])
    resolution = np.asarray([int(r['resolution']) for r in rows])
    chosen = np.argmax(dice,axis=1) if choice is None else np.asarray(choice)
    def stat(mask):
        d=dice[mask]; h=iou[mask]; c=chosen[mask]; ids=np.arange(len(c))
        if not len(c):return None
        return {'count':len(c),'baseline_soft_dice':float(d[:,0].mean()),
                'selected_soft_dice':float(d[ids,c].mean()),
                'oracle_soft_dice':float(d.max(1).mean()),
                'baseline_hard_iou':float(h[:,0].mean()),
                'selected_hard_iou':float(h[ids,c].mean()),
                'selected_candidate_counts':np.bincount(c,minlength=4).tolist(),
                'selector_matches_best':float((c==d.argmax(1)).mean()),
                'selected_beats_baseline_fraction':float((d[ids,c]>d[:,0]+1e-6).mean()),
                'selected_worse_than_baseline_fraction':float((d[ids,c]<d[:,0]-1e-6).mean())}
    result={'all':stat(np.ones(len(rows),dtype=bool)),
            'fixed_angles':{str(a):stat((variant==0)&(np.abs(angle-a)<1e-6)) for a in (0,30,45)},
            'random_angle_bins':{f'{a}-{a+45}':stat((variant!=0)&(angle>=a)&(angle<a+45)) for a in range(0,360,45)},
            'by_resolution':{str(s):stat(resolution==s) for s in (16,24,32,48,64,128)}}
    return result


class Confidence(nn.Module):
    def __init__(self):
        super().__init__()
        self.net=nn.Sequential(nn.Linear(192,64),nn.SiLU(),nn.Linear(64,1))
    def forward(self,x):
        return self.net(x).squeeze(-1)


def train_confidence(device,epochs):
    # Fixed protocol and fixed epoch count: the 80 validation structures are
    # evaluated only after training and do not select a checkpoint.
    train=np.load(OUT/'TRAIN_FEATURES.npz')
    val=np.load(OUT/'VAL_FEATURES.npz')
    x=torch.from_numpy(train['features']).to(device).float()
    y=torch.from_numpy(train['dice']).to(device).float()
    original.base.previous.seed_everything(SEED)
    model=Confidence().to(device)
    optimizer=torch.optim.AdamW(model.parameters(),lr=0.001,weight_decay=1e-4)
    rng=np.random.default_rng(SEED)
    history=[]
    for epoch in range(epochs):
        order=rng.permutation(len(x));loss_total=0.
        for chunk in np.array_split(order,int(np.ceil(len(order)/1024))):
            ids=torch.from_numpy(chunk).to(device)
            prediction=model(x[ids]);truth=y[ids]
            loss=F.mse_loss(prediction,truth)
            optimizer.zero_grad(set_to_none=True);loss.backward();optimizer.step()
            loss_total+=float(loss.detach())*len(chunk)
        history.append(loss_total/len(x))
        if (epoch+1)%10==0:
            print(json.dumps({'epoch':epoch+1,'train_mse':history[-1]}),flush=True)
    with torch.inference_mode():
        vx=torch.from_numpy(val['features']).to(device).float()
        scores=torch.cat([model(vx[i:i+2048]) for i in range(0,len(vx),2048)]).cpu().numpy()
    data=original.prepare(original.base.load_metadata(device),device)
    result=summarize(data,val['index'],val['dice'],val['iou'],scores.argmax(axis=1))
    result.update({'epochs':epochs,'training_cases':len(x),'validation_cases':len(vx),
                   'training_structures':len(data['split']['train']),'validation_structures':len(data['split']['val']),
                   'loss':'mean squared error predicting each candidate soft Dice',
                   'encoder_and_field':'frozen original 400-step checkpoint',
                   'selection':'highest predicted quality; no validation-based checkpoint selection',
                   'loss_history':history})
    torch.save({'model':model.state_dict(),'epochs':epochs,'seed':SEED},OUT/'CONFIDENCE.pt')
    (OUT/'CONFIDENCE_METRICS.json').write_text(json.dumps(result,indent=2)+'\n',encoding='utf8')
    print(json.dumps({'complete':'confidence','validation':result['all']}),flush=True)


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('action',choices=('preflight','val','train','confidence'))
    parser.add_argument('--device',default='cuda')
    parser.add_argument('--epochs',type=int,default=30)
    args=parser.parse_args()
    device=torch.device(args.device)
    if args.action=='preflight':preflight(device)
    elif args.action in ('val','train'):extract(device,args.action)
    else:train_confidence(device,args.epochs)


if __name__=='__main__':main()
