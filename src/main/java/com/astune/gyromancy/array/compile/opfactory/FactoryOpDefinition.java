package com.astune.gyromancy.array.compile.opfactory;

import com.astune.gyromancy.api.symbol.PositionedGlyph;
import com.astune.gyromancy.array.compile.CompileResult;
import com.astune.gyromancy.array.compile.OpDefinition;
import com.astune.gyromancy.array.compile.OpInput;
import com.astune.gyromancy.array.compile.OpInputMatcher;
import com.astune.gyromancy.compile.operator.CompiledOp;
import com.astune.gyromancy.compile.operator.OpResolveContext;
import com.astune.gyromancy.compile.operator.ShapeOp;
import com.astune.gyromancy.compile.position.PositionOp;
import com.astune.gyromancy.compile.vector.VectorOp;
import net.minecraft.resources.ResourceLocation;

import java.util.ArrayList;
import java.util.List;
import java.util.Objects;

/** A functional definition whose matching and binding contract is a factory schema. */
public final class FactoryOpDefinition implements OpDefinition {
    @FunctionalInterface
    public interface Compiler {
        CompileResult<CompiledOp> compile(OpResolveContext context, PositionedGlyph boundary,
                                          List<OpInput> matchedInputs, List<OpInput> inputs,
                                          OpFactoryArguments arguments);
    }

    private final ResourceLocation id;
    private final OpFactorySchema schema;
    private final OpFactoryBinder binder;
    private final List<OpInputMatcher> match;
    private final List<OpInputMatcher> accepted;
    private final Compiler compiler;

    private FactoryOpDefinition(ResourceLocation id, OpFactorySchema schema, Compiler compiler) {
        this.id = Objects.requireNonNull(id, "id");
        this.schema = Objects.requireNonNull(schema, "schema");
        this.binder = new OpFactoryBinder(schema);
        this.match = buildMatch(schema);
        this.accepted = buildAccepted(schema);
        this.compiler = Objects.requireNonNull(compiler, "compiler");
    }

    public static Builder builder(ResourceLocation id) {
        return new Builder(id);
    }

    public static OpDefinition create(ResourceLocation id, Compiler compiler) {
        return builder(id)
                .schema(FactorySchemas.schemaFor(id))
                .compile(compiler)
                .build();
    }

    public OpFactorySchema schema() {
        return schema;
    }

    @Override
    public ResourceLocation id() {
        return id;
    }

    @Override
    public List<OpInputMatcher> match() {
        return match;
    }

    @Override
    public List<OpInputMatcher> accepted() {
        return accepted;
    }

    @Override
    public CompileResult<CompiledOp> compile(PositionedGlyph boundary,
                                             List<OpInput> matchedInputs,
                                             List<OpInput> inputs) {
        return compile(OpResolveContext.forStatic(boundary), boundary, matchedInputs, inputs);
    }

    @Override
    public CompileResult<CompiledOp> compile(OpResolveContext context,
                                             PositionedGlyph boundary,
                                             List<OpInput> matchedInputs,
                                             List<OpInput> inputs) {
        CompileResult<OpFactoryArguments> bound = binder.bind(inputs);
        if (bound instanceof CompileResult.Failure<OpFactoryArguments> failure) {
            return new CompileResult.Failure<>(failure.diagnostics());
        }
        return compiler.compile(context, boundary, matchedInputs, inputs,
                ((CompileResult.Success<OpFactoryArguments>) bound).value());
    }

    private static List<OpInputMatcher> buildMatch(OpFactorySchema schema) {
        List<OpInputMatcher> matchers = new ArrayList<>();
        for (OpFactoryParameter parameter : schema.parameters()) {
            for (int count = 0; count < parameter.min(); count++) {
                matchers.add(matcherFor(parameter));
            }
        }
        return List.copyOf(matchers);
    }

    private static List<OpInputMatcher> buildAccepted(OpFactorySchema schema) {
        List<OpInputMatcher> matchers = new ArrayList<>();
        for (OpFactoryParameter parameter : schema.parameters()) {
            if (parameter.max() <= parameter.min() || parameter.max() == 0) continue;
            matchers.add(matcherFor(parameter));
        }
        return List.copyOf(matchers);
    }

    private static OpInputMatcher matcherFor(OpFactoryParameter parameter) {
        return switch (parameter.kind()) {
            case RUNE -> OpInputMatcher.rune(parameter.symbolId());
            case SECRET_TEXT -> OpInputMatcher.secretText();
            case SHAPE -> OpInputMatcher.anyOf(List.of(
                    OpInputMatcher.op(ShapeOp.class),
                    OpInputMatcher.rawGroupMatching(parameter.groupFilter())));
            case VECTOR -> OpInputMatcher.anyOf(List.of(
                    OpInputMatcher.op(VectorOp.class),
                    OpInputMatcher.rawGroupMatching(parameter.groupFilter())));
            case POSITION -> OpInputMatcher.anyOf(List.of(
                    OpInputMatcher.op(PositionOp.class),
                    OpInputMatcher.rawGroupMatching(parameter.groupFilter())));
            case COMPILED -> parameter.compiledType() != null
                    ? OpInputMatcher.op(parameter.compiledType())
                    : OpInputMatcher.opMatching(parameter.compiledFilter());
            case RAW_GROUP -> OpInputMatcher.rawGroupMatching(parameter.groupFilter());
        };
    }

    public static final class Builder {
        private final ResourceLocation id;
        private OpFactorySchema schema;
        private Compiler compiler;

        private Builder(ResourceLocation id) {
            this.id = Objects.requireNonNull(id, "id");
        }

        public Builder schema(OpFactorySchema schema) {
            this.schema = schema;
            return this;
        }

        public Builder compile(Compiler compiler) {
            this.compiler = compiler;
            return this;
        }

        public OpDefinition build() {
            return new FactoryOpDefinition(id, schema, compiler);
        }
    }
}
