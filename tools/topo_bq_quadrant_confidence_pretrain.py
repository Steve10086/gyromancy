#!/usr/bin/env python3
"""Previous frozen-field/frozen-confidence BQ pretraining with 0-90 field."""
import topo_bq_frozen_fourwarp_pretrain as prior

prior.OUT = prior.base.ROOT/'build/topo_vector_calibration_round10/bq_quadrant_confidence_pretrain'
prior.FIELD_CHECKPOINT = prior.base.ROOT/'build/topo_vector_calibration_round10/bq_tran_reconstruct_quadrant_equal_data/BEST.pt'
prior.CONFIDENCE_CHECKPOINT = prior.base.ROOT/'build/topo_vector_calibration_round10/bq_tran_quadrant_four_rotated_templates/CONFIDENCE.pt'

if __name__=='__main__':
    prior.main()
