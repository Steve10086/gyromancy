#!/usr/bin/env python3
"""Measure impact of deterministic near-tie selection against saved results."""
import csv
import json
import time
import numpy as np
import torch
import topo_bq_quadrant_posttrain as post
import topo_bq_pixel_stable as stable
import topo_bq_tran_reconstruct as rec
import probe_bq_posttrain_topk as probe

OUT=post.OUT/'pixel_topk_audit'


def main():
    torch.set_num_threads(1);device=torch.device('cuda')
    md=post.load_data(post.MAIN_DATA,device);test=post.load_reused_test(md,device)
    model=stable.use_stable(probe.load_model(test,device));report={}
    for label,data in [('reused_test',test),('seen_fit',md)]:
        model.prepare_templates(data['target_masks'])
        indices=list(range(len(data['rows']))) if label=='reused_test' else [i for n in data['split']['val'] for i in data['groups'][n]]
        with (OUT/f'{label}_PREDICTIONS.csv').open(encoding='utf8',newline='') as f:prior=list(csv.DictReader(f))
        old=np.load(OUT/f'{label}_SCORES.npz')
        key=lambda r:(r['symbol'],r['source_case'],str(r['variant']),str(r['resolution']))
        lookup={key(r):i for i,r in enumerate(prior)};out=[];names=data['names'];cand=torch.arange(len(names),device=device)
        items=[(i,[data['name_index'][data['rows'][i]['symbol']]]) for i in indices];start=time.monotonic()
        with torch.inference_mode():
            for _,whole in rec.batching.split_batches(data,items):
                for j in range(0,len(whole),4):
                    part=whole[j:j+4];q=torch.cat([rec.base.get_query(data,i,device) for i,_ in part]);ids=cand.view(1,-1).expand(len(q),-1)
                    overlap,score=probe.rank_scores(model,q,ids)
                    pix=overlap.argsort(dim=1,descending=True);rank=score.argsort(dim=1,descending=True)
                    for z,(i,_) in enumerate(part):
                        r=data['rows'][i];key0=(r['symbol'],r.get('source_case',r['image_path']),str(r.get('variant',0)),str(r['resolution']))
                        pos=lookup[key0];priorrow=prior[pos];true=data['name_index'][r['symbol']]
                        oldkeep=np.argsort(-old['overlap'][pos],kind='stable')[:22];oldpred=oldkeep[np.argmax(old['main'][pos,oldkeep])]
                        top=pix[z,:22];pred=int(top[score[z,top].argmax()]);winner=int(rank[z,0])
                        out.append({'symbol':r['symbol'],'source_case':key0[1],'resolution':int(r['resolution']),'angle':float(r['angle']),
                            'old_full_correct':int(int(priorrow['main_rank'])==1),'new_full_correct':int(winner==true),
                            'old_top22_correct':int(oldpred==true),'new_top22_correct':int(pred==true),
                            'old_full_prediction':priorrow['baseline_predicted_symbol'],'new_full_prediction':names[winner]})
                    if len(out)%200<4:print(json.dumps({'stable_dataset':label,'cases':len(out),'total':len(indices)}),flush=True)
        with (OUT/f'{label}_STABLE_PREDICTIONS.csv').open('w',encoding='utf8',newline='') as f:
            w=csv.DictWriter(f,fieldnames=list(out[0]));w.writeheader();w.writerows(out)
        report[label]={'cases':len(out),'old_full_correct':sum(r['old_full_correct'] for r in out),
            'new_full_correct':sum(r['new_full_correct'] for r in out),'old_top22_correct':sum(r['old_top22_correct'] for r in out),
            'new_top22_correct':sum(r['new_top22_correct'] for r in out),
            'full_pred_changed':sum(r['old_full_prediction']!=r['new_full_prediction'] for r in out),
            'seconds':time.monotonic()-start}
        print(json.dumps({label:report[label]}),flush=True)
    report['tie_epsilon']=stable.TIE_EPS
    (OUT/'STABLE_TIE_AUDIT.json').write_text(json.dumps(report,indent=2)+'\n',encoding='utf8')


if __name__=='__main__':main()
