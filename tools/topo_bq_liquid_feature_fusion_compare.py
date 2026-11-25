#!/usr/bin/env python3
"""Compare old/new alignment on the same held-out symbols and reused test."""
import json

import torch

import topo_bq_liquid_feature_fusion as fusion
import topo_bq_quadrant_posttrain as post


def main():
    torch.set_num_threads(1);device=torch.device('cuda');data=post.load_data(post.MAIN_DATA,device)
    selected=set(post.subset(data,data['split']['val'],32,post.SEED+9))
    held=[i for n in data['split']['val'] for i in data['groups'][n] if i not in selected]
    test=post.load_reused_test(data,device)
    field=torch.load(post.OUT/'FIELD_SELECTION_BEST.pt',map_location='cpu',weights_only=False)['model']
    old=post.initial_matcher(field,device)
    old.load_state_dict(torch.load(post.OUT/'MAIN_SELECTION_BEST.pt',map_location='cpu',weights_only=False)['model'],strict=True)
    new=fusion.new_model(device)
    new.load_state_dict(torch.load(fusion.OUT/'BEST.pt',map_location='cpu',weights_only=False)['model'],strict=True)
    results={}
    for name,model,fn in [('pixel_first',old,post.main_evaluate),('feature_first',new,fusion.evaluate)]:
        for split,d,indices in [('heldout_other',data,held),('reused_test',test,list(range(len(test['rows']))))]:
            model.aligner.cache_templates(d['target_masks'])
            results.setdefault(name,{})[split]=fn(model,d,indices,device)
            print(json.dumps({'model':name,'split':split,**results[name][split]}),flush=True)
    (fusion.OUT/'INDEPENDENT_COMPARISON.json').write_text(json.dumps(results,indent=2),encoding='utf8')


if __name__=='__main__':main()
