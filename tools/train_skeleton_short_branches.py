"""Train one classifier for terminal short branches before the topology gate."""
import argparse
import json
from pathlib import Path
import shutil

import numpy as np
from PIL import Image
import torch
from torch import nn
from torch.nn import functional as F

import train_skeleton_edits as edits


OUT = edits.OUTPUT.parent / 'learned_short_branch_detector_v1'
STEPS = 14 * 72
BATCH = 128


class ShortBranchDetector(nn.Module):
    def __init__(self):
        super().__init__()
        self.patch = nn.Sequential(nn.Conv2d(2, 12, 3, padding=1), nn.GELU(),
                                   nn.Conv2d(12, 16, 3, stride=2, padding=1), nn.GELU(),
                                   nn.AdaptiveAvgPool2d((2, 2)), nn.Flatten())
        self.readout = nn.Sequential(nn.Linear(75, 48), nn.LayerNorm(48), nn.GELU(), nn.Linear(48, 1))

    def forward(self, patch, geometry):
        state = torch.cat((self.patch(patch.float() / 255), geometry), dim=1)
        return self.readout(state).flatten()


def checkpoint_policy(probability, defaults, target):
    options = []
    for high in np.linspace(.15, .95, 17):
        for low in (-1., .05, .10, .20, .30, .40):
            if low >= high:
                continue
            picked = edits.policy(0, probability, defaults, low, high)
            metrics = edits.confusion(picked, target)
            tp, fp, fn = (metrics[k] for k in ('tp', 'fp', 'fn'))
            options.append((2 * tp / max(2 * tp + fp + fn, 1), float(high), float(low)))
    _, high, low = max(options)
    return low, high


def train(output):
    output.mkdir(parents=True, exist_ok=True)
    for name in ('INPUTS.tsv', 'METADATA.json'):
        shutil.copyfile(edits.OUTPUT / name, output / name)
    metadata = {int(i): row for i, row in edits.read(output / 'METADATA.json')['rows'].items()}
    with np.load(edits.OUTPUT / 'PROPOSALS.npz') as data:
        mask = data['keys'][:, 1] == 0
        keys, shape, patches = (data[k][mask] for k in ('keys', 'shape', 'patches'))
    ids, _, _, leaves, labels, default = keys.T
    dimensions = {}
    for i in set(ids):
        with Image.open(metadata[i]['path']) as image:
            dimensions[i] = max(image.size)
    shape[:, 4] = np.array([dimensions[i] / 48 for i in ids])
    split = np.array([metadata[i]['split'] for i in ids])
    # Query rasters already share coordinates with their vector annotations.
    # Apply the same detector to registered templates during scoring.
    query = np.array([metadata[i]['kind'] == 'query' for i in ids])
    supervised = (labels >= 0) & query
    train_ids = np.flatnonzero(supervised & (split == 'train'))
    val = supervised & (split == 'dev')
    test = supervised & (split == 'test')
    torch.set_num_threads(2)
    torch.manual_seed(edits.SEED)
    rng = np.random.default_rng(edits.SEED)
    device = torch.device('cuda' if torch.cuda.is_available() else 'cpu')
    model = ShortBranchDetector().to(device)
    x, g, y = (torch.from_numpy(a).to(device) for a in (patches, shape, labels.astype(np.float32)))
    opt = torch.optim.AdamW(model.parameters(), lr=.002)
    for step in range(STEPS):
        ids_step = rng.choice(train_ids, BATCH)
        loss = F.binary_cross_entropy_with_logits(model(x[ids_step], g[ids_step]), y[ids_step])
        opt.zero_grad(set_to_none=True)
        loss.backward()
        opt.step()
        if (step+1) % 252 == 0:
            print('step', step+1, 'loss', round(loss.item(), 4), flush=True)
    model.eval()
    with torch.inference_mode():
        scores = np.concatenate([model(a, b).sigmoid().cpu().numpy() for a, b in
                                 zip(x.split(2048), g.split(2048), strict=True)])
    low, high = checkpoint_policy(scores[val], default[val], labels[val].astype(bool))
    choice = edits.policy(0, scores, default, low, high)
    plans = {i: dict(id=i, branches=[], links=[], splits=[], oracleBranches=[], oracleLinks=[]) for i in metadata}
    for i, leaf, now, before in zip(ids, leaves, choice, default, strict=True):
        if now != before:
            plans[i]['branches'].append(dict(leaf=int(leaf), remove=not bool(now)))
    metrics = dict(low=low, high=high, steps=STEPS, batch=BATCH, training_labels=len(train_ids),
                   baseline=edits.confusion(default[test].astype(bool), labels[test].astype(bool)),
                   learned=edits.confusion(choice[test], labels[test].astype(bool)))
    torch.save(dict(model=model.state_dict(), low=low, high=high), output / 'SHORT_BRANCH.pt')
    edits.write_lines(output / 'PLANS.jsonl', plans.values())
    (output / 'LOCAL_METRICS.json').write_text(json.dumps(metrics, indent=2), encoding='utf8')
    print(json.dumps(metrics, indent=2), flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('phase', choices=('train', 'report'))
    parser.add_argument('--out', type=Path, default=OUT)
    args = parser.parse_args()
    {'train': train, 'report': edits.report}[args.phase](args.out)
