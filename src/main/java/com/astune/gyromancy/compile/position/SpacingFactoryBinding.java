package com.astune.gyromancy.compile.position;

import com.astune.gyromancy.array.compile.GroupNode;
import com.astune.gyromancy.array.compile.OpInput;

/** Raw queue bindings captured by the Spacing factory definition. */
public record SpacingFactoryBinding(
        OpInput shapeInput,
        GroupNode shapePayload,
        OpInput vectorInput,
        GroupNode vectorPayload,
        long quantity,
        boolean reverted
) {
    public boolean hasShape() {
        return shapeInput != null;
    }

    public boolean hasVector() {
        return vectorInput != null;
    }
}
