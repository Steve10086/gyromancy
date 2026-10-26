package com.astune.gyromancy.array.compile.opfactory;

import com.astune.gyromancy.compile.operator.CompiledOp;
import net.minecraft.resources.ResourceLocation;

import java.util.Objects;

/** One stable parameter slot in an Op factory definition. */
public record OpFactoryParameter(
        String name,
        OpFactoryParameterKind kind,
        int min,
        int max,
        ResourceLocation symbolId,
        Class<? extends CompiledOp> compiledType
) {
    public OpFactoryParameter {
        Objects.requireNonNull(name, "name");
        Objects.requireNonNull(kind, "kind");
        if (min < 0 || max < min) {
            throw new IllegalArgumentException("Invalid cardinality " + min + ".." + max
                    + " for parameter " + name);
        }
    }

    public static OpFactoryParameter rune(String name, ResourceLocation symbolId,
                                          int min, int max) {
        return new OpFactoryParameter(name, OpFactoryParameterKind.RUNE, min, max,
                Objects.requireNonNull(symbolId, "symbolId"), null);
    }

    public static OpFactoryParameter secretText(String name, int min, int max) {
        return new OpFactoryParameter(name, OpFactoryParameterKind.SECRET_TEXT, min, max,
                null, null);
    }

    public static OpFactoryParameter shape(String name, int min, int max) {
        return new OpFactoryParameter(name, OpFactoryParameterKind.SHAPE, min, max,
                null, null);
    }

    public static OpFactoryParameter vector(String name, int min, int max) {
        return new OpFactoryParameter(name, OpFactoryParameterKind.VECTOR, min, max,
                null, null);
    }

    public static OpFactoryParameter rawGroup(String name, int min, int max) {
        return new OpFactoryParameter(name, OpFactoryParameterKind.RAW_GROUP, min, max,
                null, null);
    }

    public static OpFactoryParameter compiled(String name, Class<? extends CompiledOp> type,
                                              int min, int max) {
        return new OpFactoryParameter(name, OpFactoryParameterKind.COMPILED, min, max,
                null, Objects.requireNonNull(type, "type"));
    }
}
