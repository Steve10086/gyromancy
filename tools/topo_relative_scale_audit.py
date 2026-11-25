#!/usr/bin/env python3
"""Find conflicting labels in the isolated rasterized scale probe."""
import csv
import json
from collections import Counter, defaultdict
from pathlib import Path
import numpy as np

ROOT=Path(__file__).resolve().parents[1]
CORPUS=ROOT/'build/topo_vector_calibration_round10/relative_scale_corpus'
with (CORPUS/'manifest.tsv').open(encoding='utf8',newline='') as f:rows=list(csv.DictReader(f,delimiter='\t'))
frames=np.load(CORPUS/'frames.npy',mmap_mode='r')
groups=defaultdict(list)
for i,frame in enumerate(frames):groups[np.packbits(frame).tobytes()].append(i)
conflicts=[ids for ids in groups.values() if len({rows[i]['symbol'] for i in ids})>1]
excluded=sorted(i for group in conflicts for i in group)
counts=Counter((rows[i]['split'],rows[i]['scale']) for i in excluded)
output={'cases':len(rows),'distinct_pixel_inputs':len(groups),'conflicting_groups':len(conflicts),
        'excluded_rows':len(excluded),'excluded_by_split_and_scale':{f'{a}:{b}':n for (a,b),n in sorted(counts.items())},
        'excluded_indices':excluded,'groups':[{'indices':g,'symbols':sorted({rows[i]['symbol'] for i in g})} for g in conflicts],
        'note':'same 32x32 input with multiple positive labels is excluded from training and all reported validation'}
path=CORPUS/'LABEL_CONFLICTS.json';path.write_text(json.dumps(output,indent=2)+'\n',encoding='utf8')
print(json.dumps({k:v for k,v in output.items() if k not in ('excluded_indices','groups')},indent=2))
