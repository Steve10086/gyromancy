#!/usr/bin/env python3
"""Run the unchanged quadrant posttraining from a symbolic-arm pretrain checkpoint.

Only FIELD_INIT and OUT are redirected; everything else (data, seed, LR, selection,
refit, evaluation) is untouched, so results compare directly with
build/.../bq_quadrant_posttrain (initialised from the round10 original pretrain).
The previous run used --microbatch 16; pass the same.

    python tools/topo_bq_quadrant_posttrain_symbolic.py S200 --preflight --microbatch 16
    python tools/topo_bq_quadrant_posttrain_symbolic.py S200 --microbatch 16
"""
import sys

import topo_bq_quadrant_posttrain as post
import topo_bq_sync_pretrain_corpus_symbolic as symbolic


def main():
    if len(sys.argv) < 2 or sys.argv[1] not in symbolic.ARMS:
        raise SystemExit(f'usage: {sys.argv[0]} {{{"|".join(symbolic.ARMS)}}} [posttrain args]')
    arm = sys.argv.pop(1)
    r11 = post.ROOT / 'build/topo_vector_calibration_round11'
    post.FIELD_INIT = r11 / f'bq_sync_pretrain_4x4_symbolic_{arm}/BEST.pt'
    post.OUT = r11 / f'bq_quadrant_posttrain_symbolic_{arm}'
    post.main()


if __name__ == '__main__':
    main()
