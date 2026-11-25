#!/usr/bin/env python3
"""Check batching, gradients, GPU memory and timing on real post-training data."""
import json
import time
import numpy as np
import torch
import topo_bq_dual_posttrain as old
import topo_bq_dual_posttrain_batched as new

torch.set_num_threads(1)
device=torch.device('cuda')
data=old.load_train(device)
model=new.load_model(device).eval()
new.OUT.mkdir(parents=True,exist_ok=True)
val=np.flatnonzero(np.isin(data['labels'],list(data['val_labels'])))[:20]
torch.cuda.reset_peak_memory_stats()
start=time.perf_counter();r1=old.evaluate(model,data,val,device,chunk=8,save_path=new.OUT/'PREFLIGHT_SERIAL.csv');torch.cuda.synchronize();t1=time.perf_counter()-start
start=time.perf_counter();r2=new.evaluate(model,data,val,device,query_batch=new.EVAL_QUERY_BATCH,chunk=8,save_path=new.OUT/'PREFLIGHT_BATCHED.csv',progress=0);torch.cuda.synchronize();t2=time.perf_counter()-start
if r1!=r2:raise AssertionError(f'evaluation mismatch {r1} != {r2}')
if (new.OUT/'PREFLIGHT_SERIAL.csv').read_bytes()!=(new.OUT/'PREFLIGHT_BATCHED.csv').read_bytes():raise AssertionError('per-case predictions differ')
fit=[n for n in data['names'] if n not in data['val_labels']]
items=new.sample(data,fit,new.SEED,0)[:2]
qi=torch.tensor([i for i,_ in items],device=device);ti=torch.tensor([t for _,t in items],device=device)
q=data['frames'][qi].float();t=data['templates'][ti].float()
model.zero_grad(set_to_none=True)
serial=[]
for i in range(2):
    logits,_=model(q[i:i+1],t[i]);serial.append(logits.detach().float())
    loss,_,_=old.match_loss(logits);(loss/2).backward()
serial_grad={n:p.grad.detach().clone() for n,p in model.named_parameters() if p.grad is not None}
model.zero_grad(set_to_none=True)
logits=new.pair_logits(model,q,t);loss=new.batch_loss(logits);loss.backward()
diff=float((logits.detach().float()-torch.stack(serial)).abs().max())
max_norm=0.0;max_relative=0.0;diff2=0.0;ref2=0.0
for n,p in model.named_parameters():
    if n not in serial_grad:continue
    d=float((p.grad-serial_grad[n]).abs().max());v=float(serial_grad[n].abs().max())
    max_norm=max(max_norm,d);max_relative=max(max_relative,d/max(v,1e-7))
    diff2+=float((p.grad-serial_grad[n]).square().sum());ref2+=float(serial_grad[n].square().sum())
global_relative=(diff2/max(ref2,1e-20))**0.5
if diff>2e-3 or global_relative>2e-3:raise AssertionError((diff,global_relative,max_norm))
if model.angle.readout[-1].weight.grad is None or not torch.isfinite(model.angle.readout[-1].weight.grad).all():raise AssertionError('angle gradient')
angle_grad=float(model.angle.readout[-1].weight.grad.norm())
optimizer=torch.optim.AdamW(model.parameters(),lr=new.LR,weight_decay=new.WD)
scaler=torch.amp.GradScaler('cuda',init_scale=512);events=[]
before=model.angle.readout[-1].weight.detach().clone()
new.train_step(model,data,fit,optimizer,scaler,0,new.SEED,device,events,new.MICROBATCH)
angle_update=float((model.angle.readout[-1].weight.detach()-before).abs().max())
if not angle_update>0:raise AssertionError('angle head did not update')
out={'eval_cases':len(val),'serial_seconds':t1,'batched_seconds':t2,'eval_query_batch':new.EVAL_QUERY_BATCH,'same_eval_metrics':True,
     'logit_max_abs_difference':diff,'gradient_max_absolute_difference':max_norm,'gradient_max_parameter_relative_difference':max_relative,'gradient_global_relative_l2_difference':global_relative,
     'cuda_peak_allocated_gib':torch.cuda.max_memory_allocated()/2**30,'cuda_peak_reserved_gib':torch.cuda.max_memory_reserved()/2**30,
     'matching_only':True,'angle_head_gradient_norm':angle_grad,'real_64_query_update_angle_max':angle_update,'amp_retries':len(events)}
new.OUT.mkdir(parents=True,exist_ok=True)
(new.OUT/'PREFLIGHT.json').write_text(json.dumps(out,indent=2),encoding='utf8')
print(json.dumps(out,indent=2),flush=True)
