package com.astune.gyromancy.compile.position;

import com.astune.gyromancy.compile.operator.ShapeOp;
import com.astune.gyromancy.compile.vector.VectorOp;

/** Resolved queue bindings captured by the Spacing factory definition. */
public record SpacingFactoryBinding(
        ShapeOp shape,
        VectorOp vector,
        long quantity,
        boolean reverted,
        boolean uniform
) {
    public SpacingFactoryBinding(ShapeOp shape, VectorOp vector, long quantity, boolean reverted) {
        this(shape, vector, quantity, reverted, false);
    }
    public boolean hasShape() {
        return shape != null;
    }

    public boolean hasVector() {
        return vector != null;
    }
}
