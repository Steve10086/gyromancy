package com.astune.gyromancy.array.compile.opfactory;

import com.astune.gyromancy.api.symbol.PositionedGlyph;
import com.astune.gyromancy.array.compile.CompileResult;
import com.astune.gyromancy.array.compile.GroupCompiler;
import com.astune.gyromancy.array.compile.OpDefinition;
import com.astune.gyromancy.array.compile.OpInput;
import com.astune.gyromancy.array.compile.OpInputMatcher;
import com.astune.gyromancy.compile.operator.CompiledOp;
import com.astune.gyromancy.compile.operator.OpResolveContext;
import net.minecraft.resources.ResourceLocation;

import java.lang.reflect.InvocationTargetException;
import java.util.ArrayList;
import java.util.IdentityHashMap;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Objects;
import java.util.concurrent.ConcurrentHashMap;

/** A functional definition whose matching and binding contract is a factory schema. */
public final class FactoryOpDefinition implements OpDefinition {
    private static final Map<Class<? extends GroupCompiler>, GroupCompiler> COMPILERS =
            new ConcurrentHashMap<>();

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
        CompileResult<ResolvedArguments> resolved = resolveArguments(
                ((CompileResult.Success<OpFactoryArguments>) bound).value(),
                matchedInputs, inputs, context);
        if (resolved instanceof CompileResult.Failure<ResolvedArguments> failure) {
            return new CompileResult.Failure<>(failure.diagnostics());
        }
        ResolvedArguments value = ((CompileResult.Success<ResolvedArguments>) resolved).value();
        return compiler.compile(context, boundary, value.matchedInputs(), value.inputs(),
                value.arguments());
    }

    private static CompileResult<ResolvedArguments> resolveArguments(
            OpFactoryArguments arguments, List<OpInput> matchedInputs,
            List<OpInput> inputs, OpResolveContext context) {
        Map<String, List<OpFactoryArgument>> resolvedMap = new LinkedHashMap<>();
        Map<OpInput, OpInput> replacements = new IdentityHashMap<>();
        for (Map.Entry<String, List<OpFactoryArgument>> entry : arguments.asMap().entrySet()) {
            List<OpFactoryArgument> values = new ArrayList<>(entry.getValue().size());
            for (OpFactoryArgument argument : entry.getValue()) {
                OpFactoryParameter parameter = argument.parameter();
                if (parameter.compilerClass() == null) {
                    values.add(argument);
                    continue;
                }
                if (argument.compiled() != null
                        && parameter.outputType().isInstance(argument.compiled())) {
                    values.add(argument);
                    continue;
                }
                if (argument.payload() == null) {
                    return failure("factory_parameter_unresolved",
                            "Compiler parameter " + parameter.name() + " has no raw payload");
                }
                OpResolveContext compileContext = context == null
                        ? OpResolveContext.forCompile(argument.payload().boundary())
                        : context.withTargetBoundary(argument.payload().boundary());
                CompileResult<CompiledOp> compiled = compilerFor(parameter.compilerClass())
                        .compile(argument.payload(), compileContext);
                if (compiled instanceof CompileResult.Failure<CompiledOp> failure) {
                    return new CompileResult.Failure<>(failure.diagnostics());
                }
                CompiledOp value = ((CompileResult.Success<CompiledOp>) compiled).value();
                if (!parameter.outputType().isInstance(value)) {
                    return failure("factory_parameter_type_mismatch",
                            "Compiler parameter " + parameter.name() + " produced "
                                    + value.getClass().getSimpleName() + " instead of "
                                    + parameter.outputType().getSimpleName());
                }
                OpFactoryArgument resolved = argument.withCompiled(value);
                values.add(resolved);
                replacements.put(argument.originalInput(), new OpInput.Op(
                        value, argument.sourceGroup()));
            }
            resolvedMap.put(entry.getKey(), List.copyOf(values));
        }
        List<OpInput> resolvedInputs = replaceInputs(inputs, replacements);
        List<OpInput> resolvedMatched = replaceInputs(matchedInputs, replacements);
        return new CompileResult.Success<>(new ResolvedArguments(
                new OpFactoryArguments(resolvedMap), resolvedMatched, resolvedInputs));
    }

    private static List<OpInput> replaceInputs(List<OpInput> inputs,
                                               Map<OpInput, OpInput> replacements) {
        List<OpInput> resolved = new ArrayList<>(inputs.size());
        for (OpInput input : inputs) {
            resolved.add(replacements.getOrDefault(input, input));
        }
        return List.copyOf(resolved);
    }

    private static GroupCompiler compilerFor(Class<? extends GroupCompiler> type) {
        return COMPILERS.computeIfAbsent(type, compilerClass -> {
            try {
                return compilerClass.getDeclaredConstructor().newInstance();
            } catch (InstantiationException | IllegalAccessException
                     | InvocationTargetException | NoSuchMethodException exception) {
                throw new IllegalStateException("Cannot instantiate factory compiler "
                        + compilerClass.getName(), exception);
            }
        });
    }

    private static CompileResult<ResolvedArguments> failure(String code, String message) {
        return new CompileResult.Failure<>(List.of(
                new com.astune.gyromancy.array.compile.CompileDiagnostic(code, message)));
    }

    private record ResolvedArguments(OpFactoryArguments arguments,
                                     List<OpInput> matchedInputs, List<OpInput> inputs) {}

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
        if (parameter.compilerClass() != null) {
            return OpInputMatcher.anyOf(List.of(
                    OpInputMatcher.op(parameter.outputType()),
                    OpInputMatcher.rawGroupMatching(parameter.groupFilter())));
        }
        return switch (parameter.kind()) {
            case RUNE -> OpInputMatcher.rune(parameter.symbolId());
            case SECRET_TEXT -> OpInputMatcher.secretText();
            case SOURCE -> OpInputMatcher.anyOf(List.of(
                    OpInputMatcher.sourceGroupMatching(parameter.groupFilter()),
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
