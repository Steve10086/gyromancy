#!/usr/bin/env python3
"""Validate a v3 graph-branch expansion corpus with redirected report paths.

The original v3 validator hardcodes the approved v3 corpus/report paths and the
now-absent v1/v2 corpora. This wrapper reuses its checks unchanged, points the
report directory at a new path, and uses the target corpus for the unused v1/v2
diversity references so the approved v3 artifacts are never overwritten.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
import validate_topo_branch_corpus_v3 as validator


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--corpus", required=True)
    parser.add_argument("--report-dir", required=True)
    args = parser.parse_args()
    corpus = Path(args.corpus).resolve()
    report_dir = Path(args.report_dir).resolve()
    validator.CORPUS = corpus
    validator.REPORT_DIR = report_dir
    validator.V1_CORPUS = corpus
    validator.V2_CORPUS = corpus
    sys.argv = ["validate_topo_branch_corpus_v3.py", "--corpus", str(corpus)]
    return validator.main()


if __name__ == "__main__":
    raise SystemExit(main())
