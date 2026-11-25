# Topology Matcher Research Notes

Status: historical research/debug notes. The current rewrite and its gaps are
tracked in `TOPO_MATCHER_MAINTENANCE.md`. The point/skeleton neural path is
frozen; the current raster model is an honest failing baseline, not a shipping
matcher. The production `SkeletonMatcher` is still the recognizer used by the
game.

## Historical TopoDebug Baseline

The current `TopoDebugMatcher` deliberately uses one representation for every
input, regardless of drawing size:

```text
raw matrix
  -> SkeletonMap.extractMatching
  -> TopoSignature (planar topology / WL features)
  -> TopoGeometry (continuous geometry)
  -> continuous graph-shape score
  -> template ranking
```

There are no size branches, no pixel/region fallback, and no hard structural
rejection in this path. The current template scores use:

```text
0.138 * wl
+ 0.105 * feature
+ 0.581 * geometry
+ 0.176 * shape
```

The graph-shape score uses a single fixed normalized branch-pruning limit for
topo. The production `SkeletonMatcher.computeStats` path keeps its original
`2 * K` pruning rule, so changing the topo branch limit does not change the
production recognizer.

Reference dataset at the time of writing:

- historical raw corpus: 460 captures, 159 positives, 301 `none`
- current deduplicated corpus: 387 unique captures, 155 non-`none` (153 other
  positives + 2 `shape`), 232 `none`
- historical top1: 110/159
- historical top3: 145/159
- historical macro top1: about 0.697
- historical `none` false accept: 167/301
- full test suite at this rewrite point: 601 tests, 1 failed (pre-existing
  `LightSwordLogicTest.facingAlwaysProducesExactlyOneBlockPerTickMotion`),
  7 skipped

Historically, the old TopoDebug baseline scored `shape` 2/2 on two samples.
The current raster baseline scores `shape` 0/2. Two samples are a smoke test
only, not a generalization claim; `shape` is not used for tuning.

## Rejected Approaches

These were tried during the current round and are deliberately not part of the
matcher.

### 1. Separate paths by input size or drawing type

Rejected. A matcher with one path for small glyphs, another for large glyphs,
or a skeleton/pixel/region fallback is not acceptable even if individual
examples improve. Small drawings are valid samples, not errors. The system must
have one input path and one scoring path.

### 2. Exact hard-layer rejection

Rejected. The exact topology gate rejects valid small-scale drawings before the
continuous score is computed. Examples:

- `outer_circle_1` 11×12 and 9×11 samples are valid small ring variants, but
  their skeleton counts do not exactly equal the template counts.
- `shape` 19×20 samples had `open=5, outerOpen=3`, while the template had
  `open=6, outerOpen=4`; the old gate turned the entire shape score into zero.
- `loop`, `star`, and several `outer_circle_*` samples fail the same way.

Removing the gate improves recall but also raises false accepts, so the right
answer is a unified continuous structural cost, not an exact gate with a
separate exception path.

### 3. Raw shape fallback / ad-hoc structural penalties

Rejected as a production design. These variants changed top1 and false accepts
but did not produce a coherent matcher:

- raw shape fallback made `shape` pass but increased `none` false accepts;
- per-mismatch penalties made some circle samples pass while changing unrelated
  classes;
- the behavior was hard to explain from one feature vector.

### 4. Per-template bias or per-template percentile calibration

Rejected for the target design. It can improve the training set, but it makes
the matcher depend on labeled samples for each template and does not answer the
unseen-rune requirement. The unseen-rune path must use only the registered
template and the same global scoring path.

### 5. Raster IoU / chamfer / bottom-profile experiments

These were useful diagnostics but not adopted. Normalizing whole templates and
samples to a square and comparing pixel overlap or contour distance was not
stable:

- ring variants are dominated by the large common ring, so the bottom marks are
  ignored by global overlap;
- thick and thin drawings produce different raster densities;
- template and sample stroke widths differ substantially.

The result was poor top1 and did not separate `outer_circle_1/2/3`.

### 6. Changing production `SkeletonMatcher`

Rejected. A previous change to the production branch-pruning path affected the
main recognizer as well as the research matcher. That is not acceptable. The
production path has been restored. Topo-only experiments must use topo-local
code or explicitly debug-only methods, and must be checked with the full test
suite.

## Observed Failure Modes

These are failures of the current representation, not evidence that the
recorded drawing sizes are invalid.

### Circle variants

`outer_circle_1` and `outer_circle_3` are the clearest failure. The common ring
dominates the WL and geometry descriptors, while the distinguishing bottom
marks are lost in skeleton reduction or averaged out by coarse angular bins.

The current training examples include:

- `outer_circle_1` 11×12 and 9×11: top candidates are often `fire` or unrelated
  symbols; the expected variant has a very low score.
- `outer_circle_1` 41×43: `circle_outer` ranks above `outer_circle_1`.
- `outer_circle_3` 23×20 and 41×43: the expected variant is not the top match.

### `earth` versus `split`

Both share the same hard topology and similar graph-shape scores. The current
geometry descriptor favors `split`:

- `earth` 17×11: `split=0.927`, `earth=0.922`
- `earth` 23×9: `split=0.888`, `earth=0.849`
- `earth` 19×16: `split=0.930`, `earth=0.903`

This is a missing orientation/local-edge feature, not a training-data problem.

### `dark`, `loop`, and `star`

These fail through a mixture of ranking and rejection:

- `dark` is often displaced by `revert` or `space`;
- small `loop` samples are classified as `engaging` or `dark`;
- `star` is usually ranked near the top but frequently lands in
  `NO_MATCH`/`AMBIGUOUS` because of the current score/verdict thresholds.

The current descriptors do not preserve enough local stroke evidence to make
these transitions smooth.

### `none`

The false-accept rate is high. Sorting and thresholding on a single global
score is not sufficient. The matcher needs a calibrated but template-generic
distance/acceptance model; it must not use per-rune labels for unseen runes.

## Next Brainstorm

The next matcher should keep the single-path rule but replace the representation
layer. These are candidate directions, not approved implementations.

### A. One-Shot Shape Context / Point-Set Matching

Represent each drawing and template as the same normalized point set:

- sample contour and internal stroke points at a common spatial scale;
- compute local shape-context histograms (relative radius/angle to neighboring
  points);
- match template and input points with a global assignment;
- derive similarity from the assignment cost plus a small global shape term.

Why it is promising:

- it is one-shot: a new rune needs only its template;
- local descriptors can preserve bottom tails and junction details;
- no per-rune training;
- handles non-rigid drawing variation better than global histograms.

Risks:

- thick versus thin input changes contour sampling;
- normalization can collapse small local marks;
- assignment cost must be calibrated against negatives.

### Shape-Context Trial Result

The first new path was implemented as `ShapeContextMatcher` and tested through
the unified `TopoDebugMatcher` path.

Result: **not adopted**.

- Shape-context-only top1: `41/157` positives.
- Combined with the existing descriptors, it did not improve the accepted
  top1 and lowered it to `104/159` in the current run; false accepts also rose
  to `149/301`.
- It did not fix `outer_circle_1`, `earth`, `dark`, or the other hard classes.
- The point sampling came from the same skeleton path, so it inherited the
  information loss of that representation; nearest-neighbor histogram matching
  also did not preserve the small bottom marks well.

The experiment is kept as a research note, not enabled in the matcher. A future
shape-context attempt would need a different point source and a proper
one-to-one assignment; simply adding context histograms to the current skeleton
path is not enough.

### Stroke-Graph Trial Result

The second path was implemented as `StrokeGraphMatcher`:

- every glyph/template became the same graph of skeleton edge paths;
- each edge carried normalized length, turning, endpoint angles, and an
  orientation histogram;
- edges were assigned with a Hungarian assignment;
- graph topology contributed degree/component/face similarity.

Result: **not adopted as the primary score**.

- Graph-only top1: `107/157` positives.
- Combined with the existing descriptors, the current run stayed at
  `110/159` accepted top1, while `none` false accepts rose to `183/301`.
- A weight search improved the raw ranking to `129/157`, but accepted top1
  stayed about `110/157`; the hard classes did not improve.
- `earth` improved somewhat in isolation, but `outer_circle_1`, `loop`, and
  other small-shape cases remained broken.

The graph representation is useful as a feature, but it is not sufficient by
itself. It inherits the same skeleton path loss, and the current edge
assignment cost is too tolerant of missing bottom marks.

### B. Stroke-Graph / Edge-Chain Matching

Represent the drawing as a graph of strokes, not only topology counts:

- each edge carries a polyline path, tangent sequence, length, and endpoint
  relation;
- compare graphs with continuous node/edge assignment and edit costs;
- no exact hard gate; structural mismatch is a cost, not zero;
- use the same graph building for every input.

Why it is promising:

- path-level geometry directly addresses `earth` versus `split`;
- stroke topology is still available for matching;
- the production graph-edit matcher already provides a base, but its hard
  thresholds must not be reused as the topo model.

Risks:

- graph reduction can still remove short tails;
- assignment complexity must stay acceptable for the debug path.

### C. Template Deformation Bank

At template registration, generate a deterministic family of template
deformations:

- scales within a continuous normalized range;
- small rotations;
- elastic path perturbations;
- thickness-independent centerline variants.

Every input still goes through the same path; only the template bank is larger.
This directly serves the unseen-rune requirement because the bank is generated
from the template.

Risks:

- compute cost;
- a deformation bank can hide a bad base descriptor;
- must not become a per-rune fitted model.

### Template Deformation Bank Trial Result

The third path was implemented as a template-side deformation bank. It does
not add an input-size branch: every input still enters one `recognize` path.
Each registered template is represented by its original image, its four
quarter-turn rotations, and two scale variants. The candidate score is the best
score over that template bank.

Result: **partial improvement, not adopted as sufficient**.

- accepted top1: `117/159`
- top3: `148/159`
- `none` false accept: `172/301`
- `loop`: `4/4`
- `outer_circle_1`: `2/9`
- `outer_circle_3`: `3/5`
- `dark`: `4/8`
- `earth`: `0/3`
- `star`: `0/4`
- `shape`: `2/2` held-out

Rotating/scaling templates helps `loop` and some circle and arrow cases, but it
does not recover the missing local features for `earth`, `star`, and most
`outer_circle_1` samples. It also increases false accepts. The bank remains a
research experiment, not the production path.

### Standalone Error-Overlap Validation

Before attempting a fusion, the standalone errors were compared directly on
all 159 labeled positive captures.

| Metric | Value |
|---|---:|
| Shape-context top1 | 41/159 |
| Stroke-graph top1 | 106/159 |
| Both correct | 35 |
| Shape-context only correct | 6 |
| Stroke-graph only correct | 71 |
| Both wrong | 47 |
| Union correct | 112/159 |

The error sets are not identical. The graph method is much stronger overall,
and there are 77 examples where only one method is correct. However, the
intersection is large on exactly the hard cases:

| Rune | Context correct | Graph correct | Both wrong |
|---|---:|---:|---:|
| `outer_circle_1` | 0/9 | 1/9 | 8/9 |
| `wind` | 0/9 | 1/9 | 8/9 |
| `eliminate` | 0/7 | 1/7 | 6/7 |
| `arrow` | 1/17 | 10/17 | 7/17 |
| `loop` | 1/4 | 1/4 | 2/4 |
| `dark` | 0/8 | 6/8 | 2/8 |

Conclusion: fusion is worth testing for the complementary examples, but it
cannot fix the core failure by itself. In particular, `outer_circle_1` is
failed by both methods on almost every sample, so a simple weighted fusion
would still fail that class. The shared information loss is in the input point
source and the missing local tail features, not merely in the final score.

### D. Global Metric Calibration

Use the existing 24 training runes and `none` samples only to calibrate a small
number of global weights or a global distance scale. Do not fit a per-rune
classifier or per-rune bias. Then evaluate the untouched `shape` template and
additional unseen templates.

This is acceptable only if:

- one global metric is used for every rune;
- new runes use the same metric and their template;
- no new rune requires fine-tuning;
- acceptance thresholds are calibrated on `none`, not on the held-out rune.

### E. Recommended Direction

Start with **A + B as one descriptor**, not as two alternate paths:

```text
normalized stroke points
  + path graph with geometric edge chains
  -> one feature vector / one continuous distance
  -> all templates
```

Shape context supplies robust local detail; the stroke graph supplies
topology and oriented geometry. The two are concatenated into one descriptor,
not selected by size or symbol class. The template deformation bank can be
added after the base descriptor is shown to separate the training classes.

## Global Metric Calibration Trial

A global calibration search was run over the four current score components:
`wl`, `feature`, `geometry`, and `shape`. The search used only the 24 training
runes and `none`; `shape` was held out from the objective.

The result was not adopted:

- the best raw rankings reached about `127/157` training positives;
- after applying a global score/margin threshold, accepted top1 fell to roughly
  `83-103/157`;
- false accepts remained high (`~74-143/301` depending on the operating point);
- the hard classes did not improve: `earth`, `outer_circle_1`, and `star`
  remained failures.

The search confirms that global weights are not the limiting factor. The
current four features are too lossy: no single global weighting can make a
missing bottom mark or a missing orientation distinction reappear.

## Legacy Research Audit

The earlier research was recovered from git history, not from the current
`matcher.md` or the new topo notes:

- `GRAPH_MATCHER.md`, deleted in commit `3395506`, from its parent
  `3395506^`;
- `PROBLEM.md`, deleted in commit `4dd6376`, from its parent `4dd6376^`;
- `GraphV2.md`, deleted in the same commit.

The old material already rules out several ideas:

- Hu moments, Chamfer distance, ART, Fourier descriptors, SSIM, and rigid
  Turning Function matching all failed on the 32?32 hollow-stroke data.
- Corner-graph KS scores failed because hand drawings produce too few corners.
- Skeleton graph v1/v2 using sorted global statistics failed; low-resolution
  edge-curvature profiles were recorded as having no useful discrimination.
- The old v8 added a WL graph kernel and a hard true-cycle gate; the current
  `TopoSignature`/WL path is a descendant of that work, not a new idea.
- The old docs explicitly note that connectivity (`fromId -> toId`) was not
  used in the match score, and list explicit connectivity/subgraph matching as
  un-tried.

That changes the retry list. The following are **not worth another trial**:

- shape context sampled uniformly from the current skeleton path;
- generic global metric/threshold calibration;
- another untyped edge histogram or independent edge Hungarian assignment;
- WL as a new claim;
- low-resolution curvature-profile DTW.

The following are **new relative to the old research**:

1. **Consistent node/edge assignment**: use graph connectivity to constrain
   which edges may correspond, instead of assigning edges independently.
2. **Relative branch angles at junctions**: the old docs list this as un-tried
   and it directly targets `earth`/`split` and `dark`.
3. **Endpoint/tail geometry**: no old matcher used a tail's length, direction,
   or distance from the loop; this targets the circle variants.
4. **High-resolution edge-path shape**: the old reservation about curvature
   profiles was specifically for 32?32 edges; the current normalized graph is
   128px. The retry is only valid with high-resolution resampled paths and
   connectivity constraints.

Typed point context is now a lower-priority auxiliary experiment, not a main
path: the old research already showed that global point/shape statistics are
weak, and the new all-point trial failed.

## Retry Rationale

The replacement plan must not silently repeat the failed experiments. The
following distinctions are required:

| Previous experiment | Result | Retry decision |
|---|---|---|
| All-point Shape Context | 41/159 standalone; fused version also failed | Do not retry as a standalone score. Only test typed endpoint/junction contexts after the path source is changed. |
| Stroke-graph edge assignment | 106/159 standalone; combined accepted top1 stayed about 110/159 | Retry only with a different edge cost: resampled path geometry plus explicit endpoint anchors. The previous cost used only length, turning scalar, endpoint angles, and orientation. |
| Global weight/threshold calibration | 83?103/159 accepted top1 with high false accepts | Do not retry until the feature representation changes. It cannot recover information that is absent. |
| Template deformation bank | 117/159 accepted top1, but no fix for `earth`/`star`/`outer_circle_1` | Do not use as the base strategy; it can be a later augmentation only. |
| Hard gate / raw fallback | Killed valid small drawings or raised false accepts | Do not restore either. |

The only genuinely new primary evidence in the replacement plan is:

1. **Endpoint/tail descriptors.** The previous graph experiment represented
   endpoints only through degree counts; it never measured a tail's length,
   direction, or position relative to the loop. `outer_circle_1` was failed by
   both methods, so this is the feature that must be added first.

2. **Resampled edge-path shape.** The previous `StrokeGraphMatcher` compared a
   path's length, scalar turning, endpoint directions, and orientation
   histogram, but not the intermediate path geometry. A Fr?chet/DTW-style
   resampled path cost is a different hypothesis; if it does not improve the
   edge assignment on its own, the retry is rejected.

3. **Typed shape context.** The previous shape context sampled all path points
   with nearest-neighbor matching. It is not worth retrying unchanged. It is
   worth a bounded experiment only as a conditional context on endpoints and
   junctions, with tangent-relative bins, after the path source preserves short
   branches.

The first implementation step is therefore not another weight. It is a
topo-only path graph that preserves short branches and exposes endpoints. If
that representation still loses `outer_circle_1`, the edge/context retries are
stopped rather than fused with more weights.

## Concrete Feature Replacement Plan

This is the proposed replacement, not an adopted implementation. The goal is
one descriptor pipeline for every input and every unseen template.

### Target Descriptor

Build one `GlyphDescriptor` from `SkeletonMap.extractMatching`:

```text
GlyphDescriptor
  topology
    - component count
    - degree histogram
    - loop/cycle count
  edges[]
    - normalized path length
    - resampled path points (fixed count)
    - tangent sequence
    - curvature/turning sequence
    - endpoint angles
    - relative orientation histogram
  endpoints[]
    - path length
    - distance to nearest loop/face
    - polar position relative to loop center
    - tangent direction
  pointContexts[]
    - shape context at path points
    - point type: endpoint / junction / ordinary path point
    - local tangent-relative bins
```

All coordinates are normalized by the glyph's own bounding box and a
scale-normalized path length. No input-size condition is allowed.

### Feature Decisions

| Current feature | Decision | Reason |
|---|---|---|
| `TopoSignature` WL histograms | Keep, low weight | Useful coarse prior; too lossy alone |
| Signature degree/rotation histograms | Keep in topology term | Useful only as a weak structural cost |
| `TopoGeometry` radial/angular/polar histograms | Keep, downweight | Good global prior, weak for local tails |
| `TopoGeometry` orientation histogram | Keep and strengthen | Needed for `earth` vs `split` |
| `SkeletonMatcher.topoShapeScores` graph edit | Downweight or replace | Averaged graph score hides edge differences |
| Pixel/region fallback | Do not restore | Creates two systems and size behavior |
| Per-template bias | Do not use | Fails unseen-rune requirement |
| Shape context all points | Do not use as-is | Shared skeleton loss and no point-type conditioning |
| Shape context with point types and tangent-relative coordinates | Explore | Can preserve endpoint/tail evidence |
| Stroke graph edge assignment | Keep as a feature | Useful, but not sufficient alone |

### New Primary Features

#### 1. Edge-path similarity

For every template edge and input edge:

1. Resample the path to a fixed number of arc-length points.
2. Normalize each path by the glyph scale.
3. Compute length ratio, tangent sequence distance, curvature/turning
   difference, and endpoint-angle difference.
4. Match edges with a Hungarian assignment. Unmatched edges pay a fixed cost.

This is the primary fix for `earth`/`split` and for local stroke differences.
A global graph-edit average is not enough because it averages away individual
edge errors.

#### 2. Endpoint / tail descriptor

For every degree-1 endpoint:

- distance from the nearest loop or main body, normalized by glyph scale;
- polar angle around the loop center;
- path length from the junction;
- tangent direction.

Sort endpoints canonically and compare with a small assignment or histogram.
This feature is specifically intended for `outer_circle_1/2/3`, `loop`, and
small `dark` drawings. The current skeleton representation loses exactly this
information.

#### 3. Typed point context

Use shape context only on **typed** points:

- endpoints;
- junctions;
- a fixed number of resampled path points.

Angles are relative to the local tangent, not only absolute image axes. This
makes the descriptor rotation-tolerant while retaining local tail geometry.
This is a replacement for the failed all-point shape context, not an add-on
with a large weight.

#### 4. Continuous topology cost

Replace the exact hard-layer gate with a global structural cost:

```text
topology_cost =
    w1 * degree_histogram_distance
  + w2 * loop/component mismatch
  + w3 * junction-count difference
```

No candidate is discarded before scoring.

### Proposed Score

Initial proposal, to be calibrated globally on the 24 training runes and
`none`:

```text
score =
    0.38 * edge_path_similarity
  + 0.25 * endpoint_tail_similarity
  + 0.20 * typed_context_similarity
  + 0.12 * topology_similarity
  + 0.05 * coarse_geometry_similarity
```

This is one score for all inputs. Template registration produces the same
descriptor for every rune, including unseen ones.

### What Must Not Happen

- No small/large branch.
- No per-rune weights, thresholds, or fitted classifier.
- No hard structural gate before scoring.
- No production `SkeletonMatcher` behavior changes.
- No use of `shape` labels in calibration.

### Implementation Order

1. Add the descriptor data structure and path resampling.
2. Add endpoint/tail extraction and tests on circle variants.
3. Add typed point contexts with tangent-relative bins.
4. Implement edge assignment and continuous topology cost.
5. Replace the current `TopoDebugMatcher` scoring path with this descriptor.
6. Calibrate only global weights and global accept/reject thresholds using
   the 24 training runes and `none`.
7. Run `shape` once, then test a template registered only at runtime.

### Acceptance Criteria

Before production replacement:

- every input follows exactly the same descriptor/scoring path;
- fixed no-branch behavior is covered by a test;
- `outer_circle_1/2/3`, `earth`, `dark`, `loop`, and `star` are reported
  individually;
- `none` false accept is measured at a fixed operating point;
- `shape` and a new unseen template are evaluated without retuning;
- full production tests still pass separately from the topo path.

## Decision: Do Not Continue With Feature + Linear Scoring

The node-anchored/edge-path/tail proposal is still handcrafted feature
extraction followed by a linear score. The old research already spent many
rounds on this family and repeatedly found that the individual features do not
produce a stable linear solution. Adding connectivity and relative angles may
improve a few examples, but it is not a decisive architectural difference.

The old documents must be treated as constraints:

- Hu/ART/Fourier/SSIM/Chamfer and rigid turning-function matching are out;
- low-resolution curvature profiles are out;
- untyped edge histograms and independent edge assignment are out;
- global weight calibration on the current features is out;
- WL itself is already part of the existing lineage, not a new claim.

The current run therefore should not spend another round on that same feature
bank. A genuinely different candidate is a learned one-shot metric:

- a shared encoder maps a drawing and a template into the same embedding;
- comparison is embedding distance plus a small structural gate, not manually
  weighted stroke statistics;
- a new rune is recognized by embedding its template, with no per-rune
  classifier or fine-tuning;
- `shape` remains a held-out class, and the model must be trained without its
  labels.

The repository already contains unused ML infrastructure:

```text
src/main/java/com/astune/gyromancy/symbol/MLSymbolMatcher.java
src/main/resources/assets/gyromancy/ml/symbol_siamese.onnx
src/main/resources/assets/gyromancy/ml/template_embeddings.json
train/siamese_train.py
```

That existing model was trained for an older class set and is not assumed to
work. The first experiment is to evaluate the existing encoder on the current
dataset, then retrain a template-augmented metric only if the existing model
is not useful.

### Why This Is Different

The old pipeline asked: "which handcrafted feature should get which linear
weight?" The learned metric asks: "what representation makes the same-rune
pairs close and different-rune pairs far apart?" The second question can learn
combinations that hand-authored weights did not express, and new runes can use
the same metric through their template embedding.

### First Experiment

1. Evaluate the existing ONNX embedding on the historical raw 460-capture dataset (current deduplicated corpus: 387 unique rows).
2. Compare best-template cosine/L2 classification, especially the hard classes.
3. Hold out `shape` from any fitting.
4. If the old model is unsuitable, retrain with template-preserving
   augmentation and hard-negative pairs; keep the same single encoder path.
5. Only after a learned metric beats the current baseline should any structural
   gate or graph feature be added.

## Next Round Scope

The next round will test one hypothesis only:

> A connectivity-consistent graph descriptor can separate the classes that the
> current global features average together, without changing the input path or
> using per-rune training.

### Improvement 1: Node-anchored connectivity

Build node anchors for junctions and endpoints and require edge comparison to
respect those anchors:

- node type: endpoint or junction;
- degree;
- cyclic gaps between incident edge tangents around a junction;
- relative edge direction, not only global orientation.

This directly addresses the old research finding that `fromId -> toId`
connectivity was stored but ignored. It is also different from the failed
independent edge Hungarian assignment: an edge may only be compared when its
endpoints are part of the same node correspondence.

### Improvement 2: High-resolution edge-path shape

For every edge path:

- resample by arc length;
- compare intermediate path points, not only length and scalar turning;
- use a bounded elastic distance (DTW/Fr?chet-like);
- keep the existing 128px normalized graph.

The old research rejected curvature profiles at 32?32. This is a different
hypothesis at the current normalized resolution, and it is only evaluated with
node anchors.

### Improvement 3: Endpoint/tail geometry

For every degree-1 endpoint:

- tail path length;
- distance from the nearest cycle/main body;
- direction relative to the loop center;
- polar position around the main body.

This is a new feature for `outer_circle_1/2/3`; the old graph matchers and the
new standalone edge/context trials did not use it.

### Improvement 4: Relative junction angles

At each junction, compare the cyclic sequence of outgoing edge angles. The old
research lists relative edge angles as an untried direction. This should help
`earth` versus `split` and `dark` versus its alternatives.

### Initial Score

```text
0.35 * node_anchor_similarity
+ 0.30 * anchored_edge_path_similarity
+ 0.20 * endpoint_tail_similarity
+ 0.15 * topology_similarity
```

No per-rune bias. No hard gate. No input-size branch. No new all-point shape
context. Global weights are fixed for the first experiment; calibration is
deferred until the descriptor itself improves the hard classes.

### Kill Criteria

Stop the round if any of these happens:

- `outer_circle_1` is not materially better than the current baseline;
- the node-anchored edge score does not beat the old independent edge
  assignment on `earth`/`split`;
- improvements require per-rune or per-size adjustments;
- `none` false accepts cannot be controlled without a hard gate.

### First Implementation Step

Implement the topo-only descriptor extraction and write a diagnostic that only
prints node types, degree, junction angle gaps, endpoint tails, and resampled
edge paths for the target classes. Do not change `TopoDebugMatcher` scoring
until the extracted features visibly separate the hard examples.

## Learned One-Shot Metric Trial

A template-conditioned metric encoder was trained from scratch on the 24
training runes. The two `shape` samples and its template were never used for
training. The encoder used a shared CNN, normalized embeddings, and
sample-to-template/sample-to-sample triplet pairs; `none` samples were used
only as negatives.

The first run used 500 steps and the second 2500 steps.

| Check | 500 steps | 2500 steps |
|---|---:|---:|
| held-out seen samples | 15/20 | 16/20 |
| `shape` zero-shot | 0/2 | 0/2 |
| shape top match | water | water |

The model learned the seen class pairs reasonably, but the unseen `shape`
template was not close to its samples. This reproduces the old conclusion:
small-data metric learning does not acquire the structural knowledge needed
for a new rune. It is not adopted.

The experiment remains reproducible in `train/topo_metric_train.py` (the
`train/` directory is not part of the production mod artifact).

## Next Direction Decision

Do **not** continue a global ML embedding as the next product path. The 460
capture experiment learned seen-class clusters but failed the unseen `shape`
template (`0/2`), and the old research already established that the available
data does not support a broadly generalizing similarity matrix.

Return to a traditional, but non-linear, template-conditioned algorithm:

### Elastic template registration

1. Extract the same typed landmark set from every input and template:
   endpoints, junctions, and arc-length-resampled stroke points.
2. Establish a one-to-one landmark correspondence with a typed assignment,
   using the failed shape-context result only as initialization.
3. Fit a thin-plate spline (TPS) or coherent-point-drift deformation from the
   template landmarks to the input landmarks.
4. Score the residual after deformation, the local residual distribution, and
   structural consistency (endpoints/junctions/cycles).
5. Keep one path and one set of parameters for all symbols. A new rune uses its
   template landmarks without retraining.

This differs from the failed linear feature stack: it does not learn a global
class embedding and does not reduce the decision to independently weighted
global features. It directly asks whether one template can be elastically
deformed into the observed drawing while preserving its typed landmarks.

### First Prototype

- Use the existing normalized 128px skeleton only as a landmark source.
- Implement TPS fitting in a research test or Python script first.
- Report per-class residual margins on the 24 training runes and the untouched
  `shape` template.
- Do not change `TopoDebugMatcher` scoring until the elastic registration
  clearly separates at least `outer_circle_1`, `earth`, and `loop`.

If TPS registration cannot preserve the typed landmarks, the next fallback is
explicit connected graph matching (node-to-node mapping with edge consistency),
not another nominal feature-weight adjustment.

## TPS Registration Trial

A one-shot TPS prototype was implemented in `train/topo_tps_experiment.py`.
All inputs and templates use the same path: normalize to 64?64, extract a
skeleton, build typed landmarks (endpoints/junctions/path points), initialize
correspondence with shape context, fit TPS, and score the residual between the
transformed template skeleton and the input skeleton.

Result: **failed**.

- Full positive top1: `18/159`
- `shape` zero-shot: `0/2`
- `outer_circle_1`: `0/9`
- `circle_outer`: `0/17`
- `dark`: `2/8`
- `earth`: `2/3`
- `loop`: `0/4`

The failure is not just a residual threshold. The landmark correspondence is
unstable on distorted and thick drawings, and a wrong assignment lets TPS
deform the template to the wrong shape. The residual then favors a wrong class.
This is the same class of failure seen with the earlier point-set methods, now
with an elastic deformation added.

The prototype is retained as a negative research result. It is not connected
to `TopoDebugMatcher` or production code.

## Explicit Connectivity Matcher Trial

The explicit node-anchored graph matcher was implemented in
`ExplicitGraphMatcher` and evaluated with `TopoExplicitGraphTest`.

Result: **failed and not adopted**.

- top1: `87/159`
- top3: `118/159`
- `dark`: `6/8`
- `circle_outer`: `14/17`
- `earth`: `0/3`
- `loop`: `0/4`
- `outer_circle_1`: `1/9`
- `outer_circle_2`: `0/5`
- `outer_circle_3`: `0/5`
- `star`: `0/4`
- `shape`: `0/2`, both predicted `wind`

The node-anchored/edge-consistency constraint did not fix the local-detail
classes. In its current form, the first node assignment is still driven by
coarse node descriptors; once that assignment is wrong, the edge consistency
term cannot recover the tail or junction structure.

This result does not justify another feature-weight variant. The matcher was
kept as a documented negative experiment only; `TopoDebugMatcher` and
production code were not changed.

## Synthetic Point-Pair Matcher Trial

A full synthetic round was generated with the accepted generator parameters:

- 100 random structures;
- 6 native resolutions: 8, 12, 16, 24, 32, 48;
- 6 independent curve groups;
- rotations 0, 10, 20, 30, 45, 60 degrees;
- 3600 cases, all single 8-connected components;
- all templates connected;
- no pixel noise;
- cases cropped to foreground.

A native-resolution point-pair model was trained:

- shared point encoder + relation head;
- input features include normalized position, true resolution, stroke width,
  inverse resolution, and resolution ratio;
- only synthetic structures were used for the first training;
- 80 synthetic structures for training and 20 unseen synthetic structures for
  validation;
- the real 460 captures were held out;
- `shape` was never in training.

Results:

| Evaluation | top1 | top3 |
|---|---:|---:|
| unseen synthetic structures | `360/720` | `581/720` |
| isolated real 460 | `21/159` | `41/159` |
| real fine-tune holdout | `11/20` | `15/20` |
| shape zero-shot | `2/2` | `2/2` |

The synthetic validation result is still only 50%, so the failure is not only
a synthetic-to-real domain gap: the pairwise relation head does not learn a
reliable structural metric even on held-out synthetic structures. The real
fine-tune run also remains weak, and the shape result is not meaningful because
several templates receive exactly tied scores.

The experiment is documented as negative. The synthetic data is valid and
reviewable, but the current point encoder/relation model is not adequate.

### Learning Curve Diagnosis

The native point-pair model was retrained with a synthetic train/validation
split:

- 80 synthetic structures for training, 20 unseen structures for validation;
- 2880 training cases, 720 validation cases;
- training/validation loss and pair accuracy were logged every 250 steps;
- train top1 was measured on a fixed training subset.

![Synthetic pairwise learning curve](build/topo_eval/topo_pairwise_curve.png)

The actual curve is saved at:

```text
build/topo_eval/topo_pairwise_curve.png
build/topo_eval/topo_pairwise_curve.tsv
```

The pattern is:

| Signal | Observation |
|---|---|
| train loss | falls from ~1.07 to ~0.40 |
| train pair accuracy | rises from ~0.71 to ~0.92 |
| validation pair accuracy | stays high, roughly 0.84?0.94 |
| train top1 | rises only from ~0.20 to ~0.41 |
| validation top1 | stays roughly 0.35?0.53 |
| validation top3 | stays roughly 0.69?0.80 |

This is not classic overfitting. Train and validation top1 plateau together
while pair accuracy is already high. The model learns ?this pair belongs
together? against a random negative, but it does not learn a sufficiently
discriminative ranking among many templates. The relation head can separate a
positive from an easy random negative without learning unique structure.

The lack of top1 improvement after roughly step 500 means more epochs of the
same objective are not useful. The next experiment must change the training
objective and/or matching representation, not just extend training.

At the final point, synthetic unseen-structure top1 was `359/720`; the current
real-data result was `21/159` with `shape` `0/2`. The synthetic validation
result is already weak, so the real-data failure is not explained by domain
shift alone.

### Hard-Negative Ratio Trial

The pairwise training objective was changed without introducing ranking:

- positive:negative ratio changed to `1:4`;
- at the end of every epoch, each positive structure was probed against all
  training templates;
- the top five hard-negative structures for that positive structure received
  a higher next-epoch sampling weight;
- the loss remained pairwise binary cross-entropy.

The curve is available at:

```text
build/topo_eval/topo_pairwise_curve.png
build/topo_eval/topo_pairwise_curve.tsv
```

Result after 2500 steps:

- train pair accuracy: about `0.85`
- validation pair accuracy: about `0.83`
- train top1: about `0.43`
- validation top1: about `0.475`
- validation top3: about `0.786`
- unseen synthetic structures: `342/720`
- real isolated captures: `24/159`
- `shape`: `0/2`

Increasing negative sample ratio and hard-negative resampling does not fix the
problem. The pairwise signal remains easy (positive versus sampled negatives),
while top1 stays near chance for the 80-template train set and near 0.48 for
the 20-template validation set.

The limiting factor is now clear: the point encoder plus pooled relation head
does not form discriminative structure embeddings. More negative examples
alone cannot create the missing representation. The experiment is retained as
a negative result; no production path is connected.

## Experimental Gates

Do not switch production based on one aggregate number. A candidate must report
at least:

- per-rune top1 and top3 on all 24 training runes;
- `none` false-accept rate at a fixed operating point;
- the existing hard-class set: `outer_circle_1`, `outer_circle_3`, `dark`,
  `earth`, `loop`, `star`;
- `shape` as an untouched holdout, with no weight or threshold derived from it;
- a new unseen template from the same registration path;
- identical input path for every sample, with no size/type branch;
- confirmation that production `SkeletonMatcher` behavior and its tests are
  unchanged.

## Reproduction

The current diagnostic report is written to:

```text
build/topo_eval/shape-report.txt
build/topo_eval/scores.tsv
```

The holdout evaluator is enabled only with the environment variable
`TOPO_EVAL=true`; normal test runs skip it.
