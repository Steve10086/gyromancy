#!/usr/bin/env python3
"""Generate four balanced 0-90 degree views of each round7 source case."""
import argparse
import concurrent.futures
import csv
import hashlib
import json
import os
import time
from collections import Counter, defaultdict
from pathlib import Path

import numpy as np
from PIL import Image
import topo_round7_angle360_corpus as source

OUT=source.ROOT/'build/topo_vector_calibration_round11/corpus_train_angle0_90_balanced'


def angle_for(case,variant,sector,attempt):
    value=hashlib.sha256(f'round7-quadrant-v1|{case}|{variant}|{sector}|{attempt}'.encode()).digest()
    return 15*sector+(int.from_bytes(value[:8],'big')/2**64)*15


def process(task):
    template_id,rows,validation=task
    metadata=OUT/'recovery'/f'{template_id}.json'
    if metadata.exists():
        saved=json.loads(metadata.read_text(encoding='utf8'))
        if all((OUT/r['image_path']).is_file() for r in saved['rows']):return saved
        raise RuntimeError(f'incomplete recovery {metadata}')
    counts=Counter();result=[];used_by_resolution=defaultdict(Counter)
    for row in rows:
        paths,canonical,fallback=source.original_paths(row)
        counts['originals_verified']+=1;counts['canonical_fallbacks']+=int(fallback)
        source_case=row['path'].replace('\\','/')
        resolution=int(row['resolution']);width=float(row['stroke_width_32'])
        orig=(source.structural_counts(np.asarray(Image.open(source.SOURCE/source_case).convert('L'))) if resolution==32 else None)
        use_case=False
        if resolution==32:
            ref,meta=source.fast_render(canonical,float(row['rotation']),32,width)
            ref_counts=source.structural_counts(ref) if meta['connected'] and not meta['border_pixels'] else None
            use_case=ref_counts!=orig
        used=set()
        for variant,preferred in enumerate(row['_sectors']):
            alternatives=sorted((s for s in range(6) if s!=preferred and s not in used),
                                key=lambda s:(used_by_resolution[resolution][s],s))
            sectors=([preferred] if preferred not in used else [])+alternatives
            # If fewer than four distinct sectors are feasible, retain the
            # source case and try repeats, reporting them in the corpus audit.
            sectors+=sorted((s for s in used if s not in sectors),key=lambda s:used_by_resolution[resolution][s])
            found=False
            for sector in sectors:
                for attempt in range(128):
                    angle=angle_for(source_case,variant,sector,attempt)
                    image,meta=source.fast_render(paths,angle,resolution,width)
                    if not meta['connected'] or meta['border_pixels']:
                        counts['rejected_connectivity_or_border']+=1;continue
                    if resolution==32:
                        if use_case:target=orig
                        else:
                            ref,refmeta=source.fast_render(canonical,angle,32,width)
                            target=source.structural_counts(ref) if refmeta['connected'] and not refmeta['border_pixels'] else orig
                        if source.structural_counts(image)!=target:
                            counts['rejected_cavity']+=1;continue
                    found=True;break
                if found:break
            if not found:raise RuntimeError(f'no valid quadrant sample {source_case} variant={variant}')
            counts['sector_fallbacks']+=int(sector!=preferred)
            counts['repeated_sectors_per_source']+=int(sector in used)
            used.add(sector);used_by_resolution[resolution][sector]+=1
            rel=f'cases/{Path(source_case).stem}_quadrant{variant}_s{sector}.png'
            path=OUT/rel
            if path.exists():
                if not np.array_equal(np.asarray(Image.open(path).convert('L')),image):raise RuntimeError(f'existing image mismatch {rel}')
            else:Image.fromarray(image).save(path)
            result.append({'symbol':row['symbol'],'template_id':template_id,
                'split':'val' if row['symbol'] in validation else 'train',
                'resolution':resolution,'group':int(row['group']),'source_case':source_case,
                'variant':variant,'angle':angle,'sector':sector,'image_path':rel,
                'template_path':os.path.relpath(source.SOURCE/row['template'].replace('\\','/'),OUT).replace('\\','/'),
                'stroke_width_32':width,'angle_attempt':attempt,'source_case_seed':int(row['case_seed']),
                'length_applied':int(row['length_applied']),'canonical_fallback':int(fallback),
                'cavity_reference':('original_case' if use_case else 'rotated_template') if resolution==32 else 'not_checked',
                'prepared_sha256':source.prepared_hash(image)})
            counts['generated']+=1
    saved={'template_id':template_id,'rows':result,'counts':dict(counts)}
    tmp=metadata.with_suffix(f'.{os.getpid()}.tmp');tmp.write_text(json.dumps(saved),encoding='utf8');os.replace(tmp,metadata)
    return saved


def main():
    p=argparse.ArgumentParser();p.add_argument('--workers',type=int,default=4);p.add_argument('--resume',action='store_true');args=p.parse_args()
    if OUT.exists() and not args.resume:raise FileExistsError(f'refusing to overwrite {OUT}')
    if (OUT/'AUDIT.json').exists():raise FileExistsError('corpus complete')
    (OUT/'cases').mkdir(parents=True,exist_ok=args.resume);(OUT/'recovery').mkdir(exist_ok=args.resume)
    with (source.SOURCE/'manifest.tsv').open(encoding='utf8',newline='') as f:rows=list(csv.DictReader(f,delimiter='\t'))
    split=json.loads(source.SPLIT.read_text(encoding='utf8'));validation=set(split['validation_symbols'])
    if len(rows)!=2710 or len(validation)!=10:raise ValueError('unexpected round7 data')
    blocks=defaultdict(list)
    for row in rows:blocks[(row['template_id'],row['resolution'])].append(row)
    for (template,res),group in sorted(blocks.items()):
        group.sort(key=lambda r:(int(r['group']),r['path']))
        h=hashlib.sha256(f'{template}|{res}'.encode()).digest()
        perm=np.random.default_rng(int.from_bytes(h[:8],'big')).permutation(6)
        for i,row in enumerate(group):row['_sectors']=[int(perm[(4*i+j)%6]) for j in range(4)]
    tasks=defaultdict(list)
    for row in rows:tasks[row['template_id']].append(row)
    start=time.monotonic();result=[];counts=Counter()
    with concurrent.futures.ProcessPoolExecutor(max_workers=args.workers,initializer=source.init_worker) as pool:
        futures=[pool.submit(process,(name,block,validation)) for name,block in sorted(tasks.items())]
        for i,f in enumerate(concurrent.futures.as_completed(futures),1):
            z=f.result();result.extend(z['rows']);counts.update(z['counts'])
            if i%5==0 or i==len(futures):print(json.dumps({'templates_done':i,'total':len(futures),'counts':dict(counts),'seconds':round(time.monotonic()-start,1)}),flush=True)
    result.sort(key=lambda r:(r['template_id'],r['resolution'],r['group'],r['variant']))
    per_source=Counter(r['source_case'] for r in result)
    sectors=Counter(r['sector'] for r in result)
    group_sectors=defaultdict(Counter)
    for r in result:group_sectors[(r['template_id'],r['resolution'])][r['sector']]+=1
    if len(result)!=10840 or len(per_source)!=2710 or set(per_source.values())!={4}:raise AssertionError('sample count mismatch')
    if any(not 0<=r['angle']<90 or int(r['angle']//15)!=r['sector'] for r in result):raise AssertionError('angle mismatch')
    max_imbalance=max(max([c.get(i,0) for i in range(6)])-min([c.get(i,0) for i in range(6)]) for c in group_sectors.values())
    with (OUT/'manifest.tsv').open('w',encoding='utf8',newline='') as f:
        writer=csv.DictWriter(f,fieldnames=list(result[0]),delimiter='\t');writer.writeheader();writer.writerows(result)
    (OUT/'split.json').write_bytes(source.SPLIT.read_bytes())
    audit={'source_cases':2710,'variants_per_source':4,'total':len(result),'train':sum(r['split']=='train' for r in result),
        'val':sum(r['split']=='val' for r in result),'symbols':len({r['symbol'] for r in result}),
        'six_sectors':dict(sorted(sectors.items())),'max_imbalance_per_template_resolution':max_imbalance,
        'angle_range':'[0,90)','renderer':'round7 existing vector renderer and topology checks',
        'source_manifest_sha256':source.sha(source.SOURCE/'manifest.tsv'),'manifest_sha256':source.sha(OUT/'manifest.tsv'),
        'counts':dict(counts),'seconds':time.monotonic()-start}
    (OUT/'AUDIT.json').write_text(json.dumps(audit,indent=2)+'\n',encoding='utf8');print(json.dumps(audit),flush=True)


if __name__=='__main__':main()
