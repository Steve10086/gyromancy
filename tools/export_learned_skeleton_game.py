"""Export the frozen short-branch, edge and verifier checkpoints for the game test."""
import json

import torch
from torch import nn

import eval_skeleton_branch_pipeline as pipeline
import train_skeleton_edge_cost as edge
import train_skeleton_match_verifier as verifier
from train_skeleton_short_branches import OUT as BRANCH, ShortBranchDetector


OUTPUT = edge.ROOT / 'src/main/resources/assets/gyromancy/ml/learned_skeleton'


class BranchExport(nn.Module):
    def __init__(self, model):
        super().__init__()
        self.model = model

    def forward(self, patches, geometry):
        x = self.model.patch[:4](patches.float() / 255)
        quadrants = [x[..., a:a+4, b:b+4].mean(dim=(-2, -1)) for a in (0, 3) for b in (0, 3)]
        y = torch.stack(quadrants, -1).flatten(1)
        return self.model.readout(torch.cat((y, geometry), 1)).flatten()


class EdgeEncoder(nn.Module):
    def __init__(self, model):
        super().__init__()
        self.model = model

    def forward(self, paths, context):
        path = self.model.path[:6](paths.flatten(0, 1))
        pooled = torch.stack([path[..., (i*33)//4:((i+1)*33+3)//4].mean(-1) for i in range(4)], -1)
        a = self.model.path[-1](pooled.flatten(1))
        b = self.model.context(context.flatten(0, 1))
        return self.model.encoder(torch.cat((a, b), -1)).reshape(paths.shape[0], 2, 80)


class EdgeCompare(nn.Module):
    def __init__(self, model):
        super().__init__()
        self.model = model

    def forward(self, template, query):
        return 1 - self.model.compare_encoded(template[None], query[None])[0].amax(-1).sigmoid()


class VerifyEnsemble(nn.Module):
    def __init__(self, models, cutoffs):
        super().__init__()
        self.models = nn.ModuleList(models)
        self.register_buffer('cutoffs', torch.tensor(cutoffs))

    def forward(self, info, edges, links, mask):
        scores = torch.stack([model(info, edges, links, mask > .5) for model in self.models], -1)
        return (scores.unsqueeze(-1) - self.cutoffs).mean(1)


def export(model, file, values, names, dynamic):
    torch.onnx.export(model.eval(), values, OUTPUT / file, input_names=names, output_names=['output'],
                      dynamic_axes=dynamic, opset_version=17, dynamo=False)


def main():
    torch.set_num_threads(2)
    OUTPUT.mkdir(parents=True, exist_ok=True)
    branch = ShortBranchDetector()
    ck = torch.load(BRANCH / 'SHORT_BRANCH.pt', weights_only=True, map_location='cpu')
    branch.load_state_dict(ck['model'])
    branch_export = BranchExport(branch)
    patch, geometry = torch.rand(3, 2, 13, 13)*255, torch.randn(3, 11)
    torch.testing.assert_close(branch_export(patch, geometry), branch(patch, geometry))
    export(branch_export, 'branch.onnx', (torch.zeros(3, 2, 13, 13), torch.zeros(3, 11)),
           ['patch', 'geometry'], {k: {0: 'branches'} for k in ('patch', 'geometry', 'output')})
    cost = edge.EdgeCost().eval()
    cost.load_state_dict(torch.load(edge.OUTPUT / 'BEST.pt', weights_only=True, map_location='cpu')['model'])
    x, g = torch.randn(3, 2, 8, 33), torch.randn(3, 2, 23)
    torch.testing.assert_close(EdgeEncoder(cost)(x, g), cost.encode(x[None], g[None])[0])
    export(EdgeEncoder(cost), 'edge_encoder.onnx', (torch.zeros(3, 2, 8, 33), torch.zeros(3, 2, 23)),
           ['paths', 'context'], {k: {0: 'edges'} for k in ('paths', 'context', 'output')})
    export(EdgeCompare(cost), 'edge_cost.onnx', (torch.zeros(3, 2, 80), torch.zeros(4, 2, 80)),
           ['template', 'query'], {'template': {0: 'tpl'}, 'query': {0: 'qry'}, 'output': {0: 'tpl', 1: 'qry'}})

    cases = verifier.load_candidates(pipeline.OLD / 'replay', pipeline.ranking.OUTPUT)
    changed = list(pipeline.candidates_from_replay(pipeline.OUT, cases))
    alternatives = [pipeline.alternative(a, b) for a, b in zip(cases, changed, strict=True)]
    folds = pipeline.ranking.load_json(pipeline.OLD / 'RESULTS.json')['folds']
    models, levels = [], []
    for i, fold in enumerate(folds, 1):
        reader = verifier.Verifier(True).eval()
        reader.load_state_dict(torch.load(pipeline.OLD / f'fold{i}_graph.pt', weights_only=True, map_location='cpu'))
        models.append(reader)
        cal = [r for r in alternatives if r['parent'] in fold['calibration'] and r['truth'] is None]
        margins = [max(p, default=None) for p in verifier.predict(reader, cal, torch.device('cpu'))]
        levels.append([pipeline.threshold(margins, fold['cal_baseline_accepted']),
                       pipeline.threshold(margins, int(.05 * len(cal)))])
    model = VerifyEnsemble(models, levels).eval()
    export(model, 'verifier.onnx', (torch.zeros(2, 11), torch.zeros(2, 5, 38), torch.zeros(2, 2, 5, 5), torch.ones(2, 5)),
           ['info', 'edges', 'links', 'mask'], {'info': {0: 'candidates'}, 'edges': {0: 'candidates', 1: 'edges_count'},
              'links': {0: 'candidates', 2: 'edges_count', 3: 'edges_count'}, 'mask': {0: 'candidates', 1: 'edges_count'},
              'output': {0: 'candidates'}})
    (OUTPUT/'config.json').write_text(json.dumps(dict(branch_low=ck['low'], branch_high=ck['high'], fold_cutoffs=levels), indent=2),
                                      encoding='utf8')
    # Check representative end-to-end results against the Python implementation using the exported ensemble.
    ids = (138, 564, 799, 1953, 2186, 2283, 2351, 2732, 3779, 5031, 5355, 5519)
    selected = [alternatives[i] for i in ids]
    fixtures = []
    with torch.inference_mode():
        for row in selected:
            packed = verifier.pack([row], torch.device('cpu'))
            scores = model(*packed[0]).tolist() if packed else []
            fixtures.append(dict(id=row['id'], path=row['path'], bank=row['bank'],
                                 scores=[dict(name=c['name'], alternate=bool(c['info'][-1]),
                                              margins=s) for c, s in zip(row['candidates'], scores, strict=True)]))
    (BRANCH/'JAVA_GAME_PARITY.json').write_text(json.dumps(fixtures, indent=2), encoding='utf8')
    print('exported', sorted(p.name for p in OUTPUT.iterdir()), 'fold cutoffs', levels, flush=True)


if __name__ == '__main__':
    main()
