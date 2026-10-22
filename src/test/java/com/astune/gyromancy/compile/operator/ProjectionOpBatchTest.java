package com.astune.gyromancy.compile.operator;

import org.junit.jupiter.api.Test;

import static org.junit.jupiter.api.Assertions.assertEquals;

class ProjectionOpBatchTest {
    @Test
    void batchSizeIsTenPercentWithAtLeastOneEmission() {
        assertEquals(0, ProjectionOp.batchSize(0));
        assertEquals(1, ProjectionOp.batchSize(1));
        assertEquals(1, ProjectionOp.batchSize(3));
        assertEquals(1, ProjectionOp.batchSize(10));
        assertEquals(3, ProjectionOp.batchSize(25));
    }
}
