#!/usr/bin/env python3
"""Frozen field warps shared native-resolution BQ features, not raw pixels.

Four-view selection still uses the same image Dice rule. BQ sees features
extracted before resampling, and the selected field aligns every pyramid level
to the template's spatial grid before the unchanged cross-attention scorer.
"""
import argparse
import json
import time

import torch
import torch.nn.functional as F

import topo_bq_quadrant_posttrain as post
import topo_bq_tran_reconstruct as rec

OUT=post.ROOT/'build/topo_vector_calibration_round11/bq_liquid_feature_fusion'
SEED=10531


class FeatureFusion(post.Matcher):
    @torch.no_grad()
    def selected_field(self,q,qtokens,ids):
        b,k=ids.shape;n=b*k;aligner=self.aligner
        with torch.autocast(device_type=q.device.type,enabled=False):
            tokens=aligner.template_tokens[ids].reshape(n*4,16,128)
            expanded=qtokens[:,None,None].expand(b,k,4,16,128).reshape(n*4,16,128)
            attention,_=aligner.field.field_cross(expanded,tokens,tokens,need_weights=False)
            params=aligner.field.field_head(torch.cat((expanded,attention),dim=-1).flatten(1)).float()
            unit=rec.base.unit_grid(32,32,1,q.device)
            rotations=torch.stack([torch.rot90(unit,-a,(1,2))[0] for a in range(4)])
            grid=rec.field.field_points(params,rotations.repeat(n,1,1,1))
            source=q.float().repeat_interleave(k*4,dim=0)
            warped=F.grid_sample(source,grid,mode='bilinear',padding_mode='zeros',align_corners=False)
            targets=aligner.template_masks[ids.flatten()].repeat_interleave(4,dim=0)
            scores=rec.reconstruction_scores(warped,targets)[0].reshape(n,4)
            selected=scores.argmax(1)
            chosen=params.reshape(n,4,-1)[torch.arange(n,device=q.device),selected]
            return chosen,selected.reshape(b,k)

    def fused_scores(self,q,qt,raw_maps,ids,tm):
        params,selected=self.selected_field(q,qt,ids)
        k=ids.shape[1];qm=[]
        for qmap,tmap in zip(raw_maps,tm):
            height,width=tmap.shape[-2:]
            if height!=width:raise ValueError('expected square template feature maps')
            unit=rec.base.unit_grid(height,width,1,q.device)
            rotations=torch.stack([torch.rot90(unit,-a,(1,2))[0] for a in range(4)])
            grid=rec.field.field_points(params,rotations[selected.flatten()])
            qm.append(F.grid_sample(qmap.repeat_interleave(k,dim=0).float(),grid,
                mode='bilinear',padding_mode='zeros',align_corners=False))
        return self.bq.score_maps(qm,None,tm,None).reshape_as(ids),selected

    def score_pairs(self,q,ids,targets,template_maps=None):
        qt=self.aligner.query_tokens(q);raw=self.bq.encode(q.float(),None);flat=ids.flatten()
        if template_maps is None:
            unique,inverse=torch.unique(flat,sorted=True,return_inverse=True)
            maps=self.bq.encode(targets[unique].float(),None);tm=[m[inverse] for m in maps]
        else:tm=[m[flat] for m in template_maps]
        return self.fused_scores(q,qt,raw,ids,tm)


def new_model(device):
    model=FeatureFusion().to(device)
    state=torch.load(post.OUT/'MAIN_SELECTION_BEST.pt',map_location='cpu',weights_only=False)['model']
    model.load_state_dict(state,strict=True);model.aligner.requires_grad_(False)
    expected=torch.load(post.OUT/'FIELD_SELECTION_BEST.pt',map_location='cpu',weights_only=False)['model']
    if any(not torch.equal(v,model.aligner.field.state_dict()[k].cpu()) for k,v in expected.items()):
        raise AssertionError('main and field checkpoints disagree')
    return model


def evaluate(model,data,indices,device,query_batch=4,chunk=10):
    model.eval();candidate=torch.arange(len(data['names']),device=device);ranks=[]
    items=[(i,[data['name_index'][data['rows'][i]['symbol']]]) for i in indices]
    with torch.inference_mode():
        templates=model.bq.encode(data['target_masks'].float(),None)
        for _,whole in post.batching.split_batches(data,items):
            for start in range(0,len(whole),query_batch):
                part=whole[start:start+query_batch]
                q=torch.cat([rec.base.get_query(data,i,device) for i,_ in part])
                qt=model.aligner.query_tokens(q);raw=model.bq.encode(q.float(),None);scores=[]
                for j in range(0,len(candidate),chunk):
                    ids=candidate[j:j+chunk].view(1,-1).expand(len(q),-1)
                    tm=[m[ids.flatten()] for m in templates]
                    score,_=model.fused_scores(q,qt,raw,ids,tm);scores.append(score.float())
                order=torch.cat(scores,1).argsort(1,descending=True)
                for z,(i,_) in enumerate(part):
                    true=data['name_index'][data['rows'][i]['symbol']]
                    ranks.append(int((order[z]==true).nonzero()[0])+1)
    return {'cases':len(ranks),'top1':sum(x==1 for x in ranks),'top3':sum(x<=3 for x in ranks)}


def main():
    p=argparse.ArgumentParser();p.add_argument('--preflight',action='store_true');p.add_argument('--max-steps',type=int,default=400)
    args=p.parse_args();torch.set_num_threads(1);device=torch.device('cuda');OUT.mkdir(parents=True,exist_ok=True)
    rec.base.previous.seed_everything(SEED);data=post.load_data(post.MAIN_DATA,device)
    model=new_model(device);model.aligner.cache_templates(data['target_masks'])
    labels=data['split']['train'];opt=torch.optim.AdamW(model.bq.parameters(),lr=post.LR,weight_decay=post.WD)
    scaler=torch.amp.GradScaler('cuda')
    if args.preflight:
        items=post.main_sample(data,labels,0,SEED);q,ids=post.frozen.get_batch(data,post.frozen.grouped_batches(data,items,4)[0],device)
        qt=model.aligner.query_tokens(q)
        _,old_choice=model.aligner.align(q,qt,ids);_,new_choice=model.selected_field(q,qt,ids)
        if not torch.equal(old_choice,new_choice):raise AssertionError('view selection changed')
        old=post.frozen.snapshot(model.aligner.field);start=time.monotonic();torch.cuda.reset_peak_memory_stats()
        stats=post.frozen.train_step(model,data,items,opt,scaler,device,microbatch=4)
        if any(not torch.equal(v,model.aligner.field.state_dict()[k].cpu()) for k,v in old.items()):raise AssertionError('field changed')
        print(json.dumps({'preflight':'passed','same_four_view_selection':True,'field_frozen':True,
            'seconds_per_step':time.monotonic()-start,'peak_gib':torch.cuda.max_memory_allocated()/2**30,'stats':stats}),flush=True);return
    path=OUT/'CHECKPOINT.pt'
    step,history,bestkey,beststep,stale=post.load_progress(path,model,opt,scaler,SEED)
    indices=post.subset(data,data['split']['val'],32,post.SEED+9);started=time.monotonic()
    while step<=args.max_steps:
        if step%post.EVAL_EVERY==0 and (not history or history[-1]['step']!=step):
            metrics=evaluate(model,data,indices,device);key=(metrics['top1'],metrics['top3'],-step)
            history.append({'step':step,'metrics':metrics})
            print(json.dumps({'phase':'selection','step':step,**metrics}),flush=True)
            if bestkey is None or key>tuple(bestkey):
                bestkey=key;beststep=step;stale=0
                torch.save({'model':post.frozen.snapshot(model),'step':step,'metrics':metrics},OUT/'BEST.pt')
            else:stale+=1
            post.save(path,model,opt,scaler,step,history,bestkey,beststep,stale,SEED)
        if step==args.max_steps or stale>=post.PATIENCE:break
        stats=post.frozen.train_step(model,data,post.main_sample(data,labels,step,SEED),opt,scaler,device,microbatch=4)
        step+=1
        if step%10==0:
            post.save(path,model,opt,scaler,step,history,bestkey,beststep,stale,SEED)
            print(json.dumps({'phase':'train','step':step,'seconds':round(time.monotonic()-started,1),'stats':stats}),flush=True)
    (OUT/'SELECTION.json').write_text(json.dumps({'best_step':beststep,'steps_run':step,'history':history,
        'initial':'MAIN_SELECTION_BEST.pt','field_frozen':True,'view_selection':'pixel soft Dice'},indent=2),encoding='utf8')
    print(json.dumps({'best_step':beststep,'steps_run':step,'best_key':bestkey}),flush=True)


if __name__=='__main__':main()
