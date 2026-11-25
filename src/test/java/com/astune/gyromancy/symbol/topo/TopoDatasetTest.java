package com.astune.gyromancy.symbol.topo;

import org.junit.jupiter.api.Test;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertNull;

class TopoDatasetTest {

    @Test
    void bareLabelsUseTheGyromancyNamespace() {
        assertEquals("gyromancy:loop", TopoDataset.normalizeLabel("loop"));
        assertEquals("other:loop", TopoDataset.normalizeLabel("other:loop"));
        assertEquals("gyromancy:none_rune", TopoDataset.normalizeLabel("none_rune"));
    }

    @Test
    void noneIsASentinelAndInvalidLabelsAreRejected() {
        assertEquals(TopoDataset.NONE_LABEL, TopoDataset.normalizeLabel("none"));
        assertEquals(TopoDataset.NONE_LABEL, TopoDataset.normalizeLabel("NONE"));
        assertNull(TopoDataset.normalizeLabel(""));
        assertNull(TopoDataset.normalizeLabel("bad name"));
    }
}
