#!/usr/bin/env python3
"""Run the unchanged synchronized 4x4 pretraining on a symbolic-template arm.

Only two module constants are redirected: the corpus directory read by
``topo_bq_sync_pretrain.load_data`` and the output directory.  Model, seed,
steps, batch construction, selection rule and evaluation are untouched, so
the result is directly comparable with build/.../bq_sync_pretrain_4x4 (arm A).

    python tools/topo_bq_sync_pretrain_symbolic_train.py S200 --preflight
    python tools/topo_bq_sync_pretrain_symbolic_train.py S200
    python tools/topo_bq_sync_pretrain_symbolic_train.py S200 --resume
"""
import sys

import topo_bq_sync_pretrain as train
import topo_bq_sync_pretrain_corpus_symbolic as symbolic


def main():
    if len(sys.argv) < 2 or sys.argv[1] not in symbolic.ARMS:
        raise SystemExit(f'usage: {sys.argv[0]} {{{"|".join(symbolic.ARMS)}}} [--preflight|--resume]')
    arm = sys.argv.pop(1)
    train.corpus.OUT = symbolic.ARMS[arm]
    train.OUT = train.post.ROOT / f'build/topo_vector_calibration_round11/bq_sync_pretrain_4x4_symbolic_{arm}'
    train.main()


if __name__ == '__main__':
    main()
