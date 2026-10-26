package com.astune.gyromancy.array.compile;

import com.astune.gyromancy.compile.operator.CompiledOp;

/**
 * An operator whose runtime form is resolved by the first-stage factory before
 * the legacy local compiler runs.
 */
public interface FactoryRuntimeOp {
    boolean needsFactoryResolution();

    CompileResult<CompiledOp> resolveFactory();
}
