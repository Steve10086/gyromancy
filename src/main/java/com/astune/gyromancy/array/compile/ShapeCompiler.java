package com.astune.gyromancy.array.compile;

import com.astune.gyromancy.compile.operator.SecretTextOp;
import com.astune.gyromancy.compile.operator.ShapeOp;

import java.util.List;

/** Concrete compiler for field-shape parameters. */
public final class ShapeCompiler extends GroupCompiler {
    public ShapeCompiler() {
        super(List.of(ShapeOp.DEFINITION, SecretTextOp.DEFINITION), Integer.MAX_VALUE);
    }
}
