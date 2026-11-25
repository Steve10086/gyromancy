#!/usr/bin/env python3
"""Hash actual BQ preprocessing for isolated IDM parity; never loads a model."""
import csv
import hashlib
import json
from pathlib import Path
import topo_bq_dual_posttrain as bq

ROOT=Path(__file__).resolve().parents[1]
TRAIN=ROOT/'build/topo_vector_calibration_round9/corpus_train_angle360'
TEST=ROOT/'build/topo_vector_calibration_round7/corpus_test'
OUT=ROOT/'build/topo_vector_calibration_round10/idm_baseline'

def rows(path):
    with path.open(encoding='utf8',newline='') as f:return list(csv.DictReader(f,delimiter='\t'))

def digest(path):return hashlib.sha256(bq.frame(path).tobytes()).hexdigest()

train,test=rows(TRAIN/'manifest.tsv'),rows(TEST/'manifest.tsv')
tr,te={},{}
for row in train:
    if row['symbol'] not in tr or row['template_id']<tr[row['symbol']]['template_id']:tr[row['symbol']]=row
for row in test:
    if row['symbol'] not in te or row['template_id']<te[row['symbol']]['template_id']:te[row['symbol']]=row
assert len(tr)==70 and len(te)==18 and len(test)==690 and not set(tr)&set(te)
result={'cases':[digest(TEST/r['path'].replace('\\','/')) for r in test],
        'templates':[digest(TRAIN/tr[n]['template_path']) for n in sorted(tr)] +
                    [digest(TEST/te[n]['template'].replace('\\','/')) for n in sorted(te)]}
OUT.mkdir(parents=True,exist_ok=True)
(OUT/'BQ_PREPROCESS_HASHES.json').write_text(json.dumps(result,indent=2)+'\n',encoding='utf8')
print('Hashed BQ preprocessing for 690 test cases and 88 templates.')
