#!/usr/bin/env python3
"""Previous positive-pair confidence protocol with the new 0-90 field."""
import topo_bq_tran_four_rotations as prior

prior.OUT = prior.ROOT/'bq_tran_quadrant_four_rotated_templates'
prior.WEIGHTS = prior.ROOT/'bq_tran_reconstruct_quadrant_equal_data/BEST.pt'

if __name__=='__main__':
    prior.main()
