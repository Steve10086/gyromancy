#!/usr/bin/env python3
"""Check optimized rasterizer against the unchanged post-training renderer."""
import json
import random
import time

import numpy as np

import topo_bq_fast_raster as fast
import topo_bq_sync_pretrain_corpus as sync
from topo_branch_generator_v3 import case_paths_v2
from topo_vector_template_corpus import case_paths_with_jitter


def main():
    sync.init_worker();names=sorted({**sync.STATE['old_data'],**sync.STATE['branch_data']})
    selected=[names[i] for i in np.linspace(0,len(names)-1,24,dtype=int)]
    checks=[];rng=random.Random(51442)
    for name in selected:
        structure,template,canonical,snap=sync.load_structure(name)
        if template is None:
            paths=sync.linked_paths(structure,case_paths_v2(structure,rng),
                [rng.uniform(.6,1.6) for _ in structure.branches],snap)
        else:paths=case_paths_with_jitter(structure,rng,.018,.12,.12)
        for resolution in sync.RESOLUTIONS:
            for _ in range(4):checks.append((paths,rng.uniform(0,90),resolution,rng.uniform(1,3)))
    start=time.monotonic();baseline=[sync.post.fast_render(*args) for args in checks]
    original=time.monotonic()-start;start=time.monotonic()
    for args,(mask,meta) in zip(checks,baseline):
        other,actual=fast.render(*args)
        if not np.array_equal(mask,other) or meta!=actual:raise AssertionError(f'pixel or topology mismatch: {args[1:]}')
    optimized=time.monotonic()-start
    print(json.dumps({'pixel_exact':len(checks),'original_seconds':round(original,3),
        'optimized_seconds':round(optimized,3),'speedup':round(original/optimized,2)}),flush=True)


if __name__=='__main__':main()
