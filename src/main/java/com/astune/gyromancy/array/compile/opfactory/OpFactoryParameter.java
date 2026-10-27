package com.astune.gyromancy.array.compile.opfactory;

import com.astune.gyromancy.array.compile.GroupNode;
import com.astune.gyromancy.compile.operator.CompiledOp;
import net.minecraft.resources.ResourceLocation;

import java.util.Objects;
import java.util.function.Predicate;

/** One stable parameter slot in an Op factory definition. */
public record OpFactoryParameter(
        String name,
        OpFactoryParameterKind kind,
        int min,
        int max,
        ResourceLocation symbolId,
        Class<? extends CompiledOp> compiledType,
        Predicate<CompiledOp> compiledFilter,
        Predicate<GroupNode> groupFilter
) {
    public OpFactoryParameter {
        Objects.requireNonNull(name, "name");
        Objects.requireNonNull(kind, "kind");
        if (min < 0 || max < min) {
            throw new IllegalArgumentException("Invalid cardinality " + min + ".." + max
                    + " for parameter " + name);
        }
        compiledFilter = compiledFilter == null ? ignored -> true : compiledFilter;
        groupFilter = groupFilter == null ? ignored -> true : groupFilter;
    }

    public static OpFactoryParameter rune(String name, ResourceLocation symbolId,
                                          int min, int max) {
        return new OpFactoryParameter(name, OpFactoryParameterKind.RUNE, min, max,
                Objects.requireNonNull(symbolId, "symbolId"), null, null, null);
    }

    public static OpFactoryParameter secretText(String name, int min, int max) {
        return new OpFactoryParameter(name, OpFactoryParameterKind.SECRET_TEXT, min, max,
                null, null, null, null);
    }

    public static OpFactoryParameter shape(String name, int min, int max) {
        return new OpFactoryParameter(name, OpFactoryParameterKind.SHAPE, min, max,
                null, null, null, null);
    }

    public static OpFactoryParameter vector(String name, int min, int max) {
        return new OpFactoryParameter(name, OpFactoryParameterKind.VECTOR, min, max,
                null, null, null, null);
    }

    public static OpFactoryParameter position(String name, int min, int max) {
        return new OpFactoryParameter(name, OpFactoryParameterKind.POSITION, min, max,
                null, null, null, null);
    }

    public static OpFactoryParameter rawGroup(String name, int min, int max) {
        return new OpFactoryParameter(name, OpFactoryParameterKind.RAW_GROUP, min, max,
                null, null, null, null);
    }

    public static OpFactoryParameter rawGroup(String name, int min, int max,
                                              Predicate<GroupNode> filter) {
        return new OpFactoryParameter(name, OpFactoryParameterKind.RAW_GROUP, min, max,
                null, null, null, filter);
    }

    public static OpFactoryParameter compiled(String name, Class<? extends CompiledOp> type,
                                              int min, int max) {
        Objects.requireNonNull(type, "type");
        return new OpFactoryParameter(name, OpFactoryParameterKind.COMPILED, min, max,
                null, type, type::isInstance, null);
    }

    public static OpFactoryParameter compiled(String name, Predicate<CompiledOp> filter,
                                              int min, int max) {
        return new OpFactoryParameter(name, OpFactoryParameterKind.COMPILED, min, max,
                null, null, filter, null);
    }

    public static OpFactoryParameter compiledAny(String name, int min, int max) {
        return new OpFactoryParameter(name, OpFactoryParameterKind.COMPILED, min, max,
                null, null, ignored -> true, null);
    }
}
