#!/usr/bin/env python3
"""4x4 field: same-size, angle-balanced 0-to-90-degree training corpus.

Identical architecture, effective batch, schedule, and angle-supervised loss to
the preceding balanced experiment; only the isolated training corpus changes.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
import random
import time

import numpy as np
import torch
import torch.nn.functional as F

import topo_bq_tran as base
import topo_bq_tran_longrange as field
import topo_bq_tran_rank_batch256 as batching
import topo_bq_tran_reconstruct as original

OUT = base.ROOT/'build/topo_vector_calibration_round10/bq_tran_reconstruct_quadrant_equal_data'
CORPUS = base.ROOT/'build/topo_synthetic_vector_expanded_cavity32_angle0_90_balanced_equal'
base.previous.CORPUS = CORPUS
ANGLE_WEIGHT = 0.1
N_BINS = 6


def angle_bin(deg):
    angle=float(deg)
    if not 0<=angle<=90:
        raise ValueError(f'training angle outside [0,90]: {angle}')
    return min(int(angle//15),5)


def build_buckets(data):
    result = {}
    for name in data['split']['train']:
        bins = [[] for _ in range(N_BINS)]
        for i in data['groups'][name]:
            bins[angle_bin(data['rows'][int(i)]['angle'])].append(int(i))
        if any(not group for group in bins):
            raise ValueError(f'empty rotation bin for {name}')
        result[name] = bins
    return result


def sample_queries(data, buckets, step):
    """64 structures x 4 distinct sectors, 42 or 43 cases per sector."""
    rng = np.random.default_rng([base.SEED, step])
    names = [str(n) for n in rng.choice(data['split']['train'], size=64, replace=False)]
    result = []
    for start in range(0, len(names), N_BINS):
        perm = rng.permutation(N_BINS)
        block=names[start:start+N_BINS]
        offsets=range(N_BINS) if len(block)==N_BINS else (0,1,3,4)
        for offset, name in zip(offsets,block):
            bins = [int(perm[(offset+j) % N_BINS]) for j in range(4)]
            for k in bins:
                case = int(rng.choice(buckets[name][k]))
                result.append((case, [data['name_index'][name]]))
    return result


def field_orientation(grid):
    """Closest rotation of a least-squares affine fit to the composed grid.

    Coordinates map template/output positions to input positions, matching the
    clockwise label convention in the existing 4x4 diagnostics. A uniform,
    symmetric unit grid makes the two columns of the design orthogonal.
    Returns unnormalized (cos-like, sin-like) and its norm.
    """
    batch, height, width, _ = grid.shape
    source = base.unit_grid(height, width, 1, grid.device)[0]
    x, y = source[...,0], source[...,1]
    gx, gy = grid[...,0], grid[...,1]
    xx = (gx*x).mean(dim=(-2,-1))/x.square().mean()
    xy = (gx*y).mean(dim=(-2,-1))/y.square().mean()
    yx = (gy*x).mean(dim=(-2,-1))/x.square().mean()
    yy = (gy*y).mean(dim=(-2,-1))/y.square().mean()
    vector = torch.stack((xx+yy, yx-xy), dim=-1)
    return vector, vector.norm(dim=-1)


def rotation_loss(params, target_radians):
    grid = field.field_points(params, base.unit_grid(32,32,len(params),params.device))
    vec, magnitude = field_orientation(grid)
    # Smooth denominator avoids atan2 and keeps the derivative bounded if a
    # strongly non-affine field makes its fitted global direction ambiguous.
    unit = vec/torch.sqrt(vec.square().sum(-1,keepdim=True)+1e-8)
    target = torch.stack((target_radians.cos(), target_radians.sin()),dim=-1)
    return (1-(unit*target).sum(-1)).mean(), magnitude


def losses(model,data,items,device):
    q,qd,t,td = original.make_batch(data,items,device)
    out,params = model(q,t)
    dice,_,_ = original.reconstruction_scores(out,t)
    geometry = field.long_range_loss(params,q,qd,t,td)
    reg = params[:,2:].float().square().mean()
    angle = torch.tensor([float(data['rows'][i]['angle']) for i,_ in items],
                         device=device,dtype=torch.float32)*(math.pi/180)
    angular,magnitude = rotation_loss(params,angle)
    return 1-dice.mean(),geometry,reg,angular,magnitude.min()


def do_step(model,data,items,opt,scaler,device,*,loss_fn=losses):
    chunks = batching.split_batches(data,items)
    for retry in range(16):
        model.train();opt.zero_grad(set_to_none=True);values=np.zeros(4);min_magnitude=float('inf')
        for side,chunk in chunks:
            with torch.autocast(device_type='cuda',dtype=torch.float16,enabled=device.type=='cuda'):
                pixel,geom,reg,angle,magnitude=loss_fn(model,data,chunk,device)
                total=pixel+original.GEOMETRY_WEIGHT*geom+original.FIELD_WEIGHT*reg+ANGLE_WEIGHT*angle
            if not torch.isfinite(total):raise ValueError('non-finite loss')
            scaler.scale(total*(len(chunk)/len(items))).backward()
            values+=np.array([float(x.detach()) for x in (pixel,geom,reg,angle)])*len(chunk)/len(items)
            min_magnitude=min(min_magnitude,float(magnitude.detach()))
        scaler.unscale_(opt)
        norm=torch.nn.utils.clip_grad_norm_(model.parameters(),base.previous.BQ_CLIP,error_if_nonfinite=False)
        if not torch.isfinite(norm):
            if not scaler.is_enabled():raise ValueError('non-finite gradient')
            old=scaler.get_scale();scaler.update(new_scale=old/2)
            print(json.dumps({'amp_overflow_retry':retry+1,'old_scale':old}),flush=True);continue
        scaler.step(opt);scaler.update()
        return {'dice_loss':float(values[0]),'symmetric_distance':float(values[1]),
                'field_unweighted':float(values[2]),'field_rotation_loss':float(values[3]),
                'field_direction_min_norm':min_magnitude,'gradient_norm':float(norm),'cases':len(items),
                'parallel_cases_max':max(len(z) for _,z in chunks),
                'chunks':[{'side':s,'cases':len(z)} for s,z in chunks],'overflow_retries':retry}
    raise RuntimeError('AMP failed to stabilize')


def evaluate(model,data,indices,device,csv_path,preview=None):
    """Original reconstruction evaluation, plus final-field angle diagnostics."""
    result=original.evaluate(model,data,indices,device,csv_path=csv_path,preview_path=preview)
    items=[(int(i),[data['name_index'][data['rows'][int(i)]['structure']]]) for i in indices]
    angles={}
    with torch.inference_mode():
        for _,chunk in batching.split_batches(data,items):
            paths=[str(data['corpus']/data['rows'][i]['image_path']) for i,_ in chunk]
            q=torch.from_numpy(np.stack([base.load_frame(p) for p in paths]).copy()).to(device).float()[:,None]
            tids=torch.tensor([ids[0] for _,ids in chunk],device=device,dtype=torch.long)
            params=model.field_parameters(q,data['target_masks'][tids].float())
            grid=field.field_points(params,base.unit_grid(32,32,len(chunk),device))
            vec,mag=field_orientation(grid)
            pred=torch.rad2deg(torch.atan2(vec[:,1],vec[:,0])).cpu().numpy()
            mag=mag.cpu().numpy()
            for j,(i,_) in enumerate(chunk):
                m=data['rows'][i]
                key=(m['structure'],m['source_case'],int(m['variant']),int(m['resolution']),int(m['group']))
                if key in angles:raise AssertionError('duplicate case key')
                angles[key]=(float(pred[j]),float(mag[j]))
    with csv_path.open(encoding='utf8',newline='') as stream:
        rows=list(csv.DictReader(stream))
    for row in rows:
        key=(row['structure'],row['source_case'],int(row['variant']),int(row['resolution']),int(row['group']))
        pred,mag=angles[key]
        row['field_fitted_rotation_deg']=pred%360
        row['field_rotation_error_deg']=(pred-float(row['true_angle'])+180)%360-180
        row['field_direction_norm']=mag
    if len(rows)!=len(angles):raise AssertionError('missing field diagnostics')
    with csv_path.open('w',encoding='utf8',newline='') as stream:
        writer=csv.DictWriter(stream,fieldnames=list(rows[0]));writer.writeheader();writer.writerows(rows)
    def stats(block):
        if not block:return {'count':0}
        error=np.array([abs(float(r['field_rotation_error_deg'])) for r in block])
        return {'count':len(block),'mae_deg':float(error.mean()),'median_deg':float(np.median(error)),
                'within_15_deg':int((error<=15).sum()),'error_at_least_150_deg':int((error>=150).sum()),
                'min_field_direction_norm':float(min(float(r['field_direction_norm']) for r in block))}
    result['final_field_angle']={'all':stats(rows),
        'original_exact_45':stats([r for r in rows if int(r['variant'])==0 and abs(float(r['true_angle'])-45)<1e-6]),
        'random_signed_bins':{f'{lo}:{lo+45}':stats([r for r in rows if int(r['variant'])>0 and lo<=((float(r['true_angle'])+180)%360-180)<lo+45]) for lo in range(-180,180,45)},
        'by_resolution':{str(z):stats([r for r in rows if int(r['resolution'])==z]) for z in (16,24,32,48,64,128)}}
    return result


def preflight(device):
    torch.set_num_threads(1);base.previous.seed_everything(base.SEED)
    audit=json.loads((CORPUS/'AUDIT.json').read_text(encoding='utf8'))
    if (audit['training_cases']!=46080 or audit['validation_cases']!=11520
        or audit['per_45_degree_bin']!={'0':23040,'1':23040}
        or set(audit['per_15_degree_sector'].values())!={7680} or not audit['validation_preserved']):
        raise AssertionError('corpus audit did not establish equal-size balanced data')
    data=original.prepare(base.load_metadata(device),device);buckets=build_buckets(data)
    items=sample_queries(data,buckets,0)
    counts=np.bincount([angle_bin(data['rows'][i]['angle']) for i,_ in items],minlength=N_BINS)
    per_structure={}
    for i,_ in items:
        m=data['rows'][i];per_structure.setdefault(m['structure'],set()).add(angle_bin(m['angle']))
    if len(items)!=256 or sorted(counts.tolist())!=[42,42,43,43,43,43] or len(per_structure)!=64 or any(len(x)!=4 for x in per_structure.values()):
        raise AssertionError('balanced sampling mismatch')
    radians=torch.tensor([-math.pi,-math.pi/2,-math.pi/6,0.,math.pi/6,math.pi/2,math.pi],device=device)
    params=torch.zeros(len(radians),2+base.COUPLINGS*4*base.CONTROL_POINTS,device=device)
    params[:,0]=radians.cos();params[:,1]=radians.sin()
    consistent,mag=rotation_loss(params,radians)
    if float(consistent.abs())>1e-5:raise AssertionError(f'angle convention mismatch: {consistent}')
    wrong=params.detach().clone();wrong[:,0]=1;wrong[:,1]=0;wrong.requires_grad_(True)
    mismatch,_=rotation_loss(wrong,radians)
    grad=torch.autograd.grad(mismatch,wrong)[0]
    if not torch.isfinite(grad).all() or float(grad.norm())<=0 or float(grad[:,2:].norm())<=0:
        raise AssertionError('orientation loss did not reach composed field controls')
    model=original.ReconstructionField().to(device)
    opt=torch.optim.AdamW(model.parameters(),lr=base.previous.BQ_LR,weight_decay=base.previous.BQ_WD)
    scaler=torch.amp.GradScaler('cuda',enabled=device.type=='cuda')
    if device.type=='cuda':torch.cuda.reset_peak_memory_stats()
    start=time.time();metrics=do_step(model,data,items,opt,scaler,device)
    if device.type=='cuda':torch.cuda.synchronize()
    print(json.dumps({'angle_bin_counts':counts.tolist(),'structures':len(per_structure),
        'pure_rotation_correct_loss':float(consistent),'incorrect_loss':float(mismatch),
        'final_field_angle_gradient':float(grad.norm()),'local_controls_angle_gradient':float(grad[:,2:].norm()),
        'full_step':metrics,'peak_gib':torch.cuda.max_memory_allocated()/2**30 if device.type=='cuda' else None,
        'seconds':round(time.time()-start,2)}),flush=True)


def checkpoint(model,opt,scaler,step,history,bestkey,beststep,overflows,config,start):
    destination=OUT/'CHECKPOINT.pt';temporary=destination.with_suffix('.tmp')
    snapshot={k:v.detach().cpu().clone() for k,v in model.state_dict().items()}
    torch.save({'model':snapshot,'optimizer':opt.state_dict(),'scaler':scaler.state_dict(),
                'step':step,'history':history,'bestkey':bestkey,'beststep':beststep,'overflows':overflows,
                'config':config,'elapsed_seconds':time.time()-start,
                'torch_rng':torch.get_rng_state(),
                'cuda_rng':torch.cuda.get_rng_state_all() if torch.cuda.is_available() else None,
                'numpy_rng':np.random.get_state(),'python_rng':random.getstate()},temporary)
    temporary.replace(destination)


def train(args):
    device=torch.device(args.device);torch.set_num_threads(1);base.previous.seed_everything(base.SEED)
    OUT.mkdir(parents=True,exist_ok=True)
    if not args.resume and any((OUT/n).exists() for n in ('RUNNING.json','BEST.pt','METRICS.json','CHECKPOINT.pt')):raise FileExistsError('refusing overwrite')
    if args.resume and not (OUT/'CHECKPOINT.pt').exists():raise FileNotFoundError('no checkpoint to resume')
    if args.resume and (OUT/'METRICS.json').exists():raise FileExistsError('experiment already finished')
    audit=json.loads((CORPUS/'AUDIT.json').read_text(encoding='utf8'))
    if (audit['training_cases']!=46080 or audit['validation_cases']!=11520
        or audit['per_45_degree_bin']!={'0':23040,'1':23040}
        or set(audit['per_15_degree_sector'].values())!={7680} or not audit['validation_preserved']):
        raise AssertionError('corpus audit did not establish equal-size balanced data')
    data=original.prepare(base.load_metadata(device),device);buckets=build_buckets(data);model=original.ReconstructionField().to(device)
    opt=torch.optim.AdamW(model.parameters(),lr=base.previous.BQ_LR,weight_decay=base.previous.BQ_WD)
    scaler=torch.amp.GradScaler('cuda',enabled=device.type=='cuda')
    rng=np.random.default_rng(base.SEED)
    subset=[int(i) for name in sorted(data['split']['val']) for i in rng.choice(data['groups'][name],size=4,replace=False)]
    train_rng=np.random.default_rng(base.SEED+1)
    train_subset=[int(i) for name in sorted(data['split']['train']) for i in train_rng.choice(data['groups'][name],size=4,replace=False)]
    config={'architecture':'BQ_TRAN_RECONSTRUCTION_FIELD_4x4','same_model_as':'bq_tran_reconstruct',
        'seed':base.SEED,'from_scratch':True,'standalone_field_only':True,'pretraining_only':True,
        'early_stopping':False,'max_steps':args.max_steps,'effective_case_batch':batching.BATCH,
        'sampling':'64 structures x4 cases; each structure covers 4 distinct 15-degree sectors; 42 or 43 cases per sector',
        'new_cases':True,'training_cases':46080,'source_case_variants':4,'per_15_degree_sector':7680,
        'training_angle_range_degrees':'[0,90)',
        'corpus_audit':str(CORPUS/'AUDIT.json'),
        'same_model_loss_and_schedule_as':'bq_tran_reconstruct_balanced_equal_data',
        'input':'native foreground crop, square pad minimum 32, no resize before field prediction',
        'target':'corresponding template, aspect-preserving resize and center pad to 32x32',
        'output':'native input resampled directly to 32x32 using one learned invertible coordinate field',
        'extra_angle_head':False,'angle_supervision':True,'angle_loss_weight':ANGLE_WEIGHT,
        'angle_supervision_target':'clockwise case angle; nearest rigid orientation of affine fit to the composed final sampling grid',
        'angle_loss':'1 - cosine between fitted field direction and target, smoothed denominator; positive pairs',
        'loss':'1 - soft Dice + symmetric foreground distance + small local-field penalty + 0.1 final-field orientation loss',
        'geometry_weight':original.GEOMETRY_WEIGHT,'field_regularizer_weight':original.FIELD_WEIGHT,
        'local_shift_limit':field.LOCAL_SHIFT,'local_log_scale_limit':field.LOCAL_LOG_SCALE,
        'model_selection':'mean soft Dice on fixed 320 held-out-structure cases, same as baseline',
        'lr_schedule_steps':batching.SCHEDULE_STEPS,'lr_warmup_steps':batching.WARMUP,
        'manifest_sha256':hashlib.sha256((data['corpus']/'manifest.tsv').read_bytes()).hexdigest()}
    history=[];bestkey=None;beststep=0;overflows=[];first=0;prior=0.;selected_at_resume=False
    if args.resume:
        saved=torch.load(OUT/'CHECKPOINT.pt',map_location='cpu',weights_only=False)
        for key in ('architecture','max_steps','effective_case_batch','angle_loss_weight','manifest_sha256'):
            if saved['config'][key]!=config[key]:raise ValueError(f'checkpoint config mismatch: {key}')
        model.load_state_dict(saved['model'],strict=True);opt.load_state_dict(saved['optimizer']);scaler.load_state_dict(saved['scaler'])
        torch.set_rng_state(saved['torch_rng'])
        if saved['cuda_rng'] is not None:torch.cuda.set_rng_state_all(saved['cuda_rng'])
        np.random.set_state(saved['numpy_rng']);random.setstate(saved['python_rng'])
        history=saved['history'];bestkey=saved['bestkey'];beststep=saved['beststep'];overflows=saved['overflows']
        first=int(saved['step']);prior=float(saved['elapsed_seconds']);selected_at_resume=bool(history and history[-1]['step']==first)
        print(json.dumps({'resume_step':first,'selection_already_done':selected_at_resume}),flush=True)
    (OUT/'RUNNING.json').write_text(json.dumps(config,indent=2)+'\n',encoding='utf8')
    start=time.time()-prior
    for step in range(first,args.max_steps+1):
        if step%base.previous.EVAL_EVERY==0 and not (step==first and selected_at_resume):
            stats=evaluate(model,data,subset,device,OUT/'SELECTION.csv');record={'step':step,**stats};history.append(record)
            print(json.dumps({'selection':record}),flush=True)
            key=(stats['all']['soft_dice_mean'],stats['all']['hard_iou_mean'],-step)
            if bestkey is None or key>bestkey:
                bestkey,beststep=key,step;snapshot={k:v.detach().cpu().clone() for k,v in model.state_dict().items()}
                torch.save({'model':snapshot,'step':step,'architecture':config['architecture'],'selection':record,'config':config},OUT/'BEST.pt')
            checkpoint(model,opt,scaler,step,history,bestkey,beststep,overflows,config,start)
        if step==args.max_steps:break
        for group in opt.param_groups:group['lr']=base.previous.lr_at(step,batching.SCHEDULE_STEPS,base.previous.BQ_LR,batching.WARMUP)
        result=do_step(model,data,sample_queries(data,buckets,step),opt,scaler,device)
        if result['overflow_retries']:overflows.append({'step':step,'retries':result['overflow_retries']})
        if (step+1)%10==0:checkpoint(model,opt,scaler,step+1,history,bestkey,beststep,overflows,config,start)
        if step==first or (step+1)%10==0:print(json.dumps({'train_step':step+1,**result,'seconds':round(time.time()-start,1)}),flush=True)
    final={k:v.detach().cpu().clone() for k,v in model.state_dict().items()}
    torch.save({'model':final,'step':step,'architecture':config['architecture'],'config':config},OUT/'LAST.pt')
    model.load_state_dict(torch.load(OUT/'BEST.pt',map_location=device,weights_only=False)['model'])
    val=evaluate(model,data,base.previous.select_indices(data,'val'),device,OUT/'VAL_RECONSTRUCTION.csv',OUT/'VAL_EXAMPLES.png')
    train_stats=evaluate(model,data,train_subset,device,OUT/'TRAIN_SAMPLE_RECONSTRUCTION.csv')
    report={**config,'steps_completed':step,'best_step':beststep,'selection_history':history,
            'validation':val,'train_sample':train_stats,'amp_overflows':overflows,'elapsed_seconds':time.time()-start,
            'interpretation':'correct template supplied; compare reconstruction and total-field orientation, not recognition accuracy'}
    (OUT/'METRICS.json').write_text(json.dumps(report,indent=2)+'\n',encoding='utf8')
    (OUT/'RUNNING.json').unlink();print('BQ_TRAN_4X4_BALANCED_ANGLE_COMPLETE',flush=True)


def main():
    p=argparse.ArgumentParser();p.add_argument('--device',default='cuda');p.add_argument('--max-steps',type=int,default=400)
    p.add_argument('--preflight',action='store_true');p.add_argument('--resume',action='store_true');args=p.parse_args()
    if args.preflight:preflight(torch.device(args.device))
    else:train(args)


if __name__=='__main__':main()
