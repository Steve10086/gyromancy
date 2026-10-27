package com.astune.gyromancy.array.compile.opfactory;

import com.astune.gyromancy.array.compile.GroupCompiler;
import com.astune.gyromancy.array.compile.GroupNode;
import com.astune.gyromancy.array.compile.PositionCompiler;
import com.astune.gyromancy.array.compile.ShapeCompiler;
import com.astune.gyromancy.array.compile.VectorCompiler;
import com.astune.gyromancy.compile.operator.CompiledOp;
import com.astune.gyromancy.compile.operator.ShapeOp;
import com.astune.gyromancy.compile.position.PositionOp;
import com.astune.gyromancy.compile.vector.VectorOp;
import net.minecraft.resources.ResourceLocation;

import java.util.Objects;
import java.util.function.Predicate;

/** One stable parameter slot in an Op factory definition. */
public record OpFactoryParameter(
        String name,
        OpFactoryParameterKind kind,
        Class<? extends GroupCompiler> compilerClass,
        Class<? extends CompiledOp> outputType,
        int min,
        int max,
        ResourceLocation symbolId,
        Class<? extends CompiledOp> compiledType,
        Predicate<CompiledOp> compiledFilter,
        Predicate<GroupNode> groupFilter
) {
    public OpFactoryParameter {
        Objects.requireNonNull(name, "name");
        if (min < 0 || max < min) {
            throw new IllegalArgumentException("Invalid cardinality " + min + ".." + max
                    + " for parameter " + name);
        }
        if (kind == null && compilerClass == null) {
            throw new IllegalArgumentException("Parameter " + name
                    + " needs a kind or compiler class");
        }
        if (compilerClass != null && outputType == null) {
            throw new IllegalArgumentException("Compiler parameter " + name
                    + " needs an output type");
        }
        compiledFilter = compiledFilter == null ? ignored -> true : compiledFilter;
        groupFilter = groupFilter == null ? ignored -> true : groupFilter;
    }

    public static OpFactoryParameter rune(String name, ResourceLocation symbolId,
                                          int min, int max) {
        return new OpFactoryParameter(name, OpFactoryParameterKind.RUNE, null, null,
                min, max, Objects.requireNonNull(symbolId, "symbolId"), null, null, null);
    }

    public static OpFactoryParameter secretText(String name, int min, int max) {
        return new OpFactoryParameter(name, OpFactoryParameterKind.SECRET_TEXT, null, null,
                min, max, null, null, null, null);
    }

    public static OpFactoryParameter shape(String name, int min, int max) {
        return shape(name, min, max, ignored -> true);
    }

    public static OpFactoryParameter shape(String name, int min, int max,
                                            Predicate<GroupNode> filter) {
        return new OpFactoryParameter(name, null, ShapeCompiler.class, ShapeOp.class,
                min, max, null, null, null, filter);
    }

    public static OpFactoryParameter vector(String name, int min, int max) {
        return vector(name, min, max, ignored -> true);
    }

    public static OpFactoryParameter vector(String name, int min, int max,
                                            Predicate<GroupNode> filter) {
        return new OpFactoryParameter(name, null, VectorCompiler.class, VectorOp.class,
                min, max, null, null, null, filter);
    }

    public static OpFactoryParameter position(String name, int min, int max) {
        return position(name, min, max, ignored -> true);
    }

    public static OpFactoryParameter position(String name, int min, int max,
                                              Predicate<GroupNode> filter) {
        return new OpFactoryParameter(name, null, PositionCompiler.class, PositionOp.class,
                min, max, null, null, null, filter);
    }

    public static OpFactoryParameter source(String name, int min, int max,
                                            Predicate<GroupNode> filter) {
        return new OpFactoryParameter(name, OpFactoryParameterKind.SOURCE, null, null,
                min, max, null, null, null, filter);
    }

    public static OpFactoryParameter rawGroup(String name, int min, int max) {
        return new OpFactoryParameter(name, OpFactoryParameterKind.RAW_GROUP, null, null,
                min, max, null, null, null, null);
    }

    public static OpFactoryParameter rawGroup(String name, int min, int max,
                                              Predicate<GroupNode> filter) {
        return new OpFactoryParameter(name, OpFactoryParameterKind.RAW_GROUP, null, null,
                min, max, null, null, null, filter);
    }

    public static OpFactoryParameter compiled(String name, Class<? extends CompiledOp> type,
                                              int min, int max) {
        Objects.requireNonNull(type, "type");
        return new OpFactoryParameter(name, OpFactoryParameterKind.COMPILED, null, null,
                min, max, null, type, type::isInstance, null);
    }

    public static OpFactoryParameter compiled(String name, Predicate<CompiledOp> filter,
                                              int min, int max) {
        return new OpFactoryParameter(name, OpFactoryParameterKind.COMPILED, null, null,
                min, max, null, null, filter, null);
    }

    public static OpFactoryParameter compiledAny(String name, int min, int max) {
        return new OpFactoryParameter(name, OpFactoryParameterKind.COMPILED, null, null,
                min, max, null, null, ignored -> true, null);
    }
}
