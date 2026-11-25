"""Post-train the sparse BQ scorer on the existing round7 hand-drawn templates."""
import argparse
import csv
import json
from pathlib import Path

import numpy as np
import torch
from torch.nn import functional as F

import topo_bq_quadrant_posttrain as post
import topo_raster_data as raster
import train_bq_parn_sparse as sparse
from topo_pm45_aspect_preserved import resize32_aspect


SOURCE = sparse.residual.OUT / 'bq_stride12_scratch_400'
OUTPUT = sparse.residual.OUT / 'bq_stride12_round7_post'


class CachedBank:
    def __init__(self, model, data):
        self.bank = sparse.Bank(data['target_masks'])
        views = self.bank.views
        with torch.no_grad():
            values = [model.templates(views[i:i + 64], self.bank.coords[i:i + 64])
                      for i in range(0, len(views), 64)]
            self.tokens = tuple(torch.cat(part) for part in zip(*values))

    def scores(self, model, query, ids):
        _, keys = self.bank.candidates(query, ids)
        return model.score(query, tuple(x[keys] for x in self.tokens), self.bank.coords[keys],
                           self.bank.mass[keys], self.bank.mask[keys])[0]


def model_from(state, device):
    model = sparse.BQScratch(stride_detail=True).to(device).eval()
    model.load_state_dict(state)
    model.requires_grad_(False)
    for level in model.reader.reader.levels:
        level.relation.requires_grad_(True)
    model.reader.reader.scorer.requires_grad_(True)
    return model


def save_model(model, step, name):
    path = OUTPUT / name
    temporary = path.with_suffix('.tmp')
    torch.save({'model': {k: v.detach().cpu() for k, v in model.state_dict().items()},
                'step': step, 'init': str(SOURCE / 'CHECKPOINT.pt')}, temporary)
    temporary.replace(path)


@torch.inference_mode()
def evaluate(model, data, bank, indices, device):
    names = data['name_index']
    items = [(i, [names.get(data['rows'][i]['symbol'], -1)]) for i in indices]
    rows = []
    for _, group in post.batching.split_batches(data, items):
        for start in range(0, len(group), 12):
            part = group[start:start + 12]
            query = sparse.original.previous.batch_queries(data, part, device)
            all_ids = torch.arange(len(names), device=device)
            logits = torch.cat([bank.scores(model, query, idx[None].expand(len(part), -1))
                                for idx in all_ids.split(20)], dim=1)
            ranked = logits.argsort(dim=1, descending=True).cpu().tolist()
            scores = logits.cpu().tolist()
            for (index, [target]), order, score in zip(part, ranked, scores):
                rank = order.index(target) + 1 if target >= 0 else None
                rows.append({'index': index, 'target': data['rows'][index]['symbol'],
                             'rank': rank, 'winner': data['names'][order[0]],
                             'score': score[order[0]], 'margin': score[order[0]] - score[order[1]]})
    return rows


def summarize(rows):
    positives = [r for r in rows if r['rank'] is not None]
    return {'cases': len(rows), 'positive_cases': len(positives),
            'top1': sum(r['rank'] == 1 for r in positives), 'top3': sum(r['rank'] <= 3 for r in positives)}


def real_data(device):
    paths = sorted(raster.SYMBOL_DIR.glob('*.png'))
    names = [f'gyromancy:{p.stem}' for p in paths]
    masks = [resize32_aspect(post.rec.base.load_frame(str(p))) for p in paths]
    with (raster.REAL_DIR / 'manifest.tsv').open(encoding='utf8', newline='') as manifest:
        rows = [{'symbol': r['label'], 'image_path': f"captures/{r['file']}"}
                for r in csv.DictReader(manifest, delimiter='\t')]
    known = set(names) | {'none'}
    if not all(r['symbol'] in known for r in rows):
        raise ValueError('Some handwritten capture labels have no project template')
    return {'rows': rows, 'corpus': raster.REAL_DIR, 'names': names,
            'name_index': {n: i for i, n in enumerate(names)},
            'target_masks': torch.from_numpy(np.stack(masks)[:, None]).to(device)}


def train(model, data, labels, steps, device, seed, evaluation=None):
    bank = CachedBank(model, data)
    params = [p for p in model.parameters() if p.requires_grad]
    optimizer = torch.optim.AdamW(params, lr=post.LR, weight_decay=post.WD)
    history = []
    best = None
    for step in range(1, steps + 1):
        items = post.main_sample(data, labels, step - 1, seed)
        assert len(items) == post.BATCH
        optimizer.zero_grad(set_to_none=True)
        stats = torch.zeros(3, device=device)
        for part in post.frozen.grouped_batches(data, items, 32):
            q = sparse.original.previous.batch_queries(data, part, device)
            ids = torch.tensor([group for _, group in part], device=device)
            logits = bank.scores(model, q, ids).float()
            targets = torch.zeros(len(q), dtype=torch.long, device=device)
            ce = F.cross_entropy(logits, targets)
            bce = F.binary_cross_entropy_with_logits(logits, (ids == ids[:, :1]).float())
            scale = len(part) / len(items)
            ((ce + .5 * bce) * scale).backward()
            stats += torch.stack((ce.detach(), bce.detach(), (logits.argmax(-1) == 0).float().mean())) * scale
        torch.nn.utils.clip_grad_norm_(params, 4., error_if_nonfinite=True)
        optimizer.step()
        if step == 1 or step % post.EVAL_EVERY == 0 or step == steps:
            ce, bce, acc = stats.tolist()
            row = {'step': step, 'ce': ce, 'bce': bce, 'train_top1': acc}
            if evaluation is not None and step > 1:
                row['validation'] = summarize(evaluate(model, data, bank, evaluation, device))
                key = (row['validation']['top1'], row['validation']['top3'])
                if best is None or key > best[0]:
                    best = (key, step)
                    save_model(model, step, 'SELECTION_BEST.pt')
            history.append(row)
            print(json.dumps({'phase': 'selection' if evaluation is not None else 'refit', **row}), flush=True)
            if evaluation is None:
                save_model(model, step, 'REFIT_LATEST.pt')
    return history, best[1] if best else None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--steps', type=int, default=280)
    args = parser.parse_args()
    if args.steps < 2:
        parser.error('--steps must be at least 2 for checkpoint selection')
    OUTPUT.mkdir(parents=True, exist_ok=False)
    device = torch.device('cuda')
    torch.set_num_threads(1)
    sparse.original.main.transfer.trial.rigid.shared.configure()
    sparse.original.main.transfer.trial.staged.SWEEP.install_cache()
    data = post.load_data(post.MAIN_DATA, device)
    state = torch.load(SOURCE / 'CHECKPOINT.pt', map_location='cpu', weights_only=True)['model']
    model = model_from(state, device)
    validation = post.subset(data, data['split']['val'], 32, post.SEED + 9)
    benchmark = summarize(evaluate(model, data, CachedBank(model, data), validation, device))
    print(json.dumps({'phase': 'baseline', 'validation': benchmark}), flush=True)
    history, step = train(model, data, data['split']['train'], args.steps, device, post.SEED + 1, validation)
    model = model_from(state, device)
    refit, _ = train(model, data, data['names'], step, device, post.SEED + 101)
    frozen = {k for k, p in model.named_parameters() if not p.requires_grad}
    drift = [k for k in frozen if not torch.equal(state[k], model.state_dict()[k].cpu())]
    if drift:
        raise AssertionError(f'Frozen parameter drift: {drift}')
    save_model(model, step, 'MODEL.pt')
    print(json.dumps({'phase': 'refit_saved', 'selected_step': step, 'checkpoint': str(OUTPUT / 'MODEL.pt')}), flush=True)

    reused = post.load_reused_test(data, device)
    real = real_data(device)
    initial = model_from(state, device)
    result = {'init': str(SOURCE / 'CHECKPOINT.pt'), 'main_manifest_sha256': post.sha(post.MAIN_DATA / 'manifest.tsv'),
              'training_cases': len(data['rows']), 'fit_symbols': len(data['split']['train']),
              'validation_symbols': len(data['split']['val']), 'batch': post.BATCH, 'lr': post.LR,
              'loss': '8-way CE + 0.5 BCE', 'checkpoint_step': step, 'baseline_validation': benchmark,
              'selection': history, 'refit': refit, 'frozen_parameter_drift': drift}
    for tag, dataset in (('reused_handdrawn_templates', reused), ('historical_game_captures', real)):
        rows = {}
        for name, arm in (('baseline', initial), ('posttrain', model)):
            rows[name] = evaluate(arm, dataset, CachedBank(arm, dataset), range(len(dataset['rows'])), device)
        result[tag] = {name: summarize(value) for name, value in rows.items()}
        (OUTPUT / f'{tag.upper()}.json').write_text(json.dumps(rows, indent=2), encoding='utf8')
        print(json.dumps({'phase': tag, **result[tag]}), flush=True)
    base, _ = sparse.original.s200.load_s200(device)
    kept, _, _ = sparse.reference.eval_bank(base, device)
    records = {tag: json.loads((SOURCE / f'{tag}_ROWS.json').read_text(encoding='utf8')) for tag in ('FULL', 'JITTER')}
    result['pretraining_holdout_posttrain'] = sparse.score_sets(model, kept, device, records, OUTPUT, score_key='bq_post')
    print(json.dumps({'phase': 'pretraining_holdout_posttrain', **result['pretraining_holdout_posttrain']}), flush=True)
    (OUTPUT / 'RESULTS.json').write_text(json.dumps(result, indent=2), encoding='utf8')


if __name__ == '__main__':
    main()
