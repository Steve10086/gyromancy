#!/usr/bin/env python3
"""BQ joint pretraining with predicted and antipodal feature alignments."""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
import sys
from pathlib import Path

import numpy as np
import torch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/'tools'))
import topo_bq_angle360_joint as joint

OUT = ROOT/'build/topo_vector_calibration_round8/bq_angle360_dual'


class BQDualAngle(joint.BQSingleAngle):
    """Reuse image encoders; match θ and θ+π then fuse equal-prior logits."""
    def score_for_angles(self, query_maps, template_maps, angle):
        # Stack both hypotheses in the batch axis, not in feature channels.
        angles=torch.cat((angle,angle+math.pi),dim=0)
        aligned=[joint.align_query_map(level,angles) for level in query_maps]
        target=[torch.cat((level,level),dim=0) for level in template_maps]
        return self.bq.score_maps(aligned,None,target,None).reshape(2,-1)

    def score_encoded(self,query,template,return_hypotheses=False):
        qmaps,qangle=query;tmaps,tangle=template
        angle_vector=self.angle.from_encoded(qangle,tangle)
        angle=joint.vector_angle(angle_vector)
        hypotheses=self.score_for_angles(qmaps,tmaps,angle)
        scores=torch.logsumexp(hypotheses.float(),dim=0)-math.log(2.0)
        if not self.training:
            self._last_hypotheses=hypotheses.detach()
        if return_hypotheses:
            return scores,angle_vector,hypotheses
        return scores,angle_vector


def evaluate_dual(model,data,indices,device,chunk=8,save_csv=None,progress=0):
    """Same scoring/ranking protocol plus observational positive-branch data."""
    model.eval();support=sorted(data['split']['val'])
    name_index={s:i for i,s in enumerate(data['names'])}
    candidate_index={s:i for i,s in enumerate(support)}
    tids=torch.tensor([name_index[s] for s in support],device=device,dtype=torch.long)
    rows=[]
    with torch.inference_mode():
        templates=model.encode(data['templates'][tids].float())
        for counter,i in enumerate(indices,1):
            item=data['rows'][int(i)]
            query=model.encode(data['frames'][int(i):int(i)+1].float())
            scores=[];angles=[];branch_scores=[]
            for start in range(0,len(support),chunk):
                values,vec=model.score_encoded(query,joint.slice_encoded(templates,start,start+chunk))
                hypotheses=model._last_hypotheses
                if not (torch.isfinite(values).all() and torch.isfinite(vec).all() and torch.isfinite(hypotheses).all()):
                    raise ValueError(f'nonfinite evaluation output for {item["source_case"]}')
                scores.append(values.float().cpu().numpy())
                angles.append(joint.vector_angle(vec).cpu().numpy())
                branch_scores.append(hypotheses.float().cpu().numpy())
            scores=np.concatenate(scores);angles=np.rad2deg(np.concatenate(angles))%360
            hypotheses=np.concatenate(branch_scores,axis=1)
            correct=candidate_index[item['structure']]
            order=np.argsort(-scores);rank=int(np.flatnonzero(order==correct)[0])+1
            true_angle=float(data['angle'][int(i)]);predicted=float(angles[correct])
            error=(predicted-true_angle+180)%360-180
            p0,p180=map(float,hypotheses[:,correct])
            offset=max(p0,p180)
            w180=math.exp(p180-offset)/(math.exp(p0-offset)+math.exp(p180-offset))
            preferred180=p180>p0
            selected=(predicted+(180.0 if preferred180 else 0.0))%360
            selected_error=(selected-true_angle+180)%360-180
            rows.append({'structure':item['structure'],'source_case':item['source_case'],
                'variant':int(item['variant']),'group':int(item['group']),'resolution':int(item['resolution']),
                'true_angle':true_angle,'predicted_angle':predicted,'angle_error':float(error),
                'rank':rank,'predicted_structure':support[int(order[0])],
                'positive_score_predicted':p0,'positive_score_opposite':p180,
                'positive_opposite_weight':w180,'positive_opposite_preferred':int(preferred180),
                'positive_preferred_angle':selected,'positive_preferred_angle_error':float(selected_error)})
            if progress and counter%progress==0:
                print(json.dumps({'eval_cases':counter,'total':len(indices)}),flush=True)
    if save_csv is not None:
        with save_csv.open('w',encoding='utf-8',newline='') as f:
            writer=csv.DictWriter(f,fieldnames=list(rows[0]));writer.writeheader();writer.writerows(rows)
    result=joint.ranking_stats(rows)
    opposite=sum(r['positive_opposite_preferred'] for r in rows)
    before=np.array([abs(r['angle_error']) for r in rows])
    preferred=np.array([abs(r['positive_preferred_angle_error']) for r in rows])
    result['positive_branch_observations']={
        'count':len(rows),'opposite_score_greater':opposite,
        'mean_opposite_fusion_weight':float(np.mean([r['positive_opposite_weight'] for r in rows])),
        'raw_angle_within10':int((before<=10).sum()),
        'higher_scoring_branch_angle_within10':int((preferred<=10).sum()),
        'raw_angle_over90':int((before>90).sum()),
        'higher_scoring_branch_angle_over90':int((preferred>90).sum()),
        'note':'Positive template selected for observation only; both branches are fused for every candidate.'}
    return result


def self_test(device):
    torch.set_num_threads(1);joint.data_module.seed_everything(joint.data_module.SEED)
    model=BQDualAngle().to(device).train()
    q=(torch.rand(1,1,32,32,device=device)>.8).float()
    t=(torch.rand(8,1,32,32,device=device)>.8).float()
    sample=torch.randn(1,3,8,8,device=device);ang=torch.tensor([0.73],device=device)
    a=joint.align_query_map(sample,ang)
    b=joint.align_query_map(sample,ang+math.pi)
    geometry=(b-torch.rot90(a,2,(-2,-1))).abs().max().item()
    if geometry>1e-4:raise AssertionError(f'antipodal geometry mismatch {geometry}')
    if device.type=='cuda':torch.cuda.reset_peak_memory_stats()
    with torch.autocast(device_type='cuda',dtype=torch.float16,enabled=device.type=='cuda'):
        scores,vec,hyp=model.score_encoded(model.encode(q),model.encode(t),return_hypotheses=True)
        hyp.retain_grad();loss,_,_=joint.match_loss(scores)
    loss.backward()
    branch_grad=hyp.grad.float().abs().sum(dim=1).cpu().tolist()
    angle_grad=model.angle.readout[-1].weight.grad.norm().item()
    if min(branch_grad)<=0 or angle_grad<=0 or not all(torch.isfinite(p.grad).all() for p in model.parameters() if p.grad is not None):
        raise AssertionError(f'invalid gradients: {branch_grad}, angle {angle_grad}')
    peak=torch.cuda.max_memory_allocated()/2**30 if device.type=='cuda' else None
    model.eval()
    with torch.inference_mode():
        direct,dv=model(q,t);qe=model.encode(q);te=model.encode(t)
        cached,cv=model.score_encoded(qe,te)
        cache_error=max((direct-cached).abs().max().item(),(dv-cv).abs().max().item())
        chunked=torch.cat([model.score_encoded(qe,joint.slice_encoded(te,i,i+2))[0] for i in range(0,8,2)])
        chunk_error=(cached-chunked).abs().max().item()
        raw_angle=joint.vector_angle(cv)
        h1=model.score_for_angles(qe[0],te[0],raw_angle)
        h2=model.score_for_angles(qe[0],te[0],raw_angle+math.pi)
        s1=torch.logsumexp(h1.float(),dim=0)-math.log(2.0)
        s2=torch.logsumexp(h2.float(),dim=0)-math.log(2.0)
        symmetry=(s1-s2).abs().max().item()
    if cache_error>1e-5 or chunk_error>1e-4 or symmetry>1e-4:
        raise AssertionError(f'cache={cache_error},chunk={chunk_error},symmetry={symmetry}')
    print(json.dumps({'antipodal_geometry_max_error':geometry,'branch_gradients':branch_grad,
        'ranking_gradient_to_angle_head':angle_grad,'cache_maxdiff':cache_error,
        'chunk_maxdiff':chunk_error,'antipodal_fusion_maxdiff':symmetry,
        'train8_peak_gib':peak,'parameters':sum(p.numel() for p in model.parameters())}),flush=True)


def main():
    if '--self-test' in sys.argv:
        parser=argparse.ArgumentParser();parser.add_argument('--self-test',action='store_true');parser.add_argument('--device',default='cuda')
        args=parser.parse_args();self_test(torch.device(args.device));return
    OUT.mkdir(parents=True,exist_ok=True)
    if any((OUT/n).exists() for n in ('BQ_ANGLE360_DUAL.pt','METRICS_DUAL.json',
                                      'BQ_ANGLE360_JOINT.pt','METRICS_JOINT.json','BEST_INTERMEDIATE.pt')):
        raise FileExistsError('refusing to overwrite existing experiment artifacts')
    joint.OUT=OUT
    joint.BQSingleAngle=BQDualAngle
    joint.evaluate=evaluate_dual
    joint.main()
    # joint.main writes recoverable raw artifacts. Finalize correctly named
    # checkpoint and metadata without touching any previous experiment.
    raw=OUT/'BQ_ANGLE360_JOINT.pt';checkpoint=OUT/'BQ_ANGLE360_DUAL.pt'
    payload=torch.load(raw,map_location='cpu',weights_only=False)
    payload.update({'architecture':'BQ32 S1 + moment-angle branch + theta/theta+180 feature alignments',
                    'angle_hypotheses':2,'fusion':'equal-prior logsumexp of matching logits'})
    torch.save(payload,checkpoint)
    metrics=json.loads((OUT/'METRICS_JOINT.json').read_text(encoding='utf8'))
    metrics.update({'architecture':payload['architecture'],'angle_hypotheses':2,
        'fusion':payload['fusion'],'checkpoint_sha256':hashlib.sha256(checkpoint.read_bytes()).hexdigest(),
        'script_sha256':hashlib.sha256(Path(__file__).read_bytes()).hexdigest()})
    (OUT/'METRICS_DUAL.json').write_text(json.dumps(metrics,indent=2)+'\n',encoding='utf8')
    print('BQ_ANGLE360_DUAL_COMPLETE',flush=True)


if __name__=='__main__':main()
