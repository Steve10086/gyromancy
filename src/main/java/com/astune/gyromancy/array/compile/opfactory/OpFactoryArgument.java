package com.astune.gyromancy.array.compile.opfactory;

import com.astune.gyromancy.array.compile.GroupNode;
import com.astune.gyromancy.array.compile.OpInput;
import com.astune.gyromancy.compile.operator.CompiledOp;

import java.util.Objects;

/** One parameter binding produced by the factory binder. */
public record OpFactoryArgument(
        OpFactoryParameter parameter,
        OpInput originalInput,
        GroupNode payload,
        CompiledOp compiled,
        int markerOrdinal
) {
    public OpFactoryArgument {
        Objects.requireNonNull(parameter, "parameter");
        Objects.requireNonNull(originalInput, "originalInput");
        if (payload == null && compiled == null
                && !(originalInput instanceof com.astune.gyromancy.array.compile.OpInput.Rune)) {
            throw new IllegalArgumentException("A factory argument needs payload or compiled op");
        }
    }

    public GroupNode sourceGroup() {
        return switch (originalInput) {
            case OpInput.RawGroup raw -> raw.group();
            case OpInput.Op op -> op.sourceGroup();
            case OpInput.Rune ignored -> null;
        };
    }

    public OpFactoryArgument withCompiled(CompiledOp compiled) {
        return new OpFactoryArgument(parameter, originalInput, payload, compiled,
                markerOrdinal);
    }

    public boolean draft() {
        return compiled == null;
    }
}
