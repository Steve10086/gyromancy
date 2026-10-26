package com.astune.gyromancy.compile.position;

import com.astune.gyromancy.Gyromancy;
import com.astune.gyromancy.api.symbol.PositionedGlyph;
import com.astune.gyromancy.array.compile.ArrayNode;
import com.astune.gyromancy.array.compile.CompileDiagnostic;
import com.astune.gyromancy.array.compile.CompileResult;
import com.astune.gyromancy.array.compile.GroupNode;
import com.astune.gyromancy.array.compile.OpDefinition;
import com.astune.gyromancy.array.compile.OpInput;
import com.astune.gyromancy.array.compile.OpInputMatcher;
import com.astune.gyromancy.array.compile.SequenceNode;
import com.astune.gyromancy.array.compile.SymbolNode;
import com.astune.gyromancy.array.compile.opfactory.OpFactoryArgument;
import com.astune.gyromancy.array.compile.opfactory.OpFactoryArguments;
import com.astune.gyromancy.array.compile.opfactory.OpFactoryBinder;
import com.astune.gyromancy.array.compile.opfactory.OpFactoryMarkers;
import com.astune.gyromancy.array.compile.opfactory.OpFactoryParameter;
import com.astune.gyromancy.array.compile.opfactory.OpFactorySchema;
import com.astune.gyromancy.compile.operator.CompiledOp;
import com.astune.gyromancy.compile.operator.OpResolveContext;
import com.astune.gyromancy.compile.operator.ShapeOp;
import com.astune.gyromancy.compile.vector.VectorOp;
import com.astune.gyromancy.symbol.SecretText;
import com.astune.gyromancy.symbol.SecretTextSymbol;
import net.minecraft.resources.ResourceLocation;

import java.util.ArrayList;
import java.util.List;

/** Static factory definition for the migrated Spacing parameter layout. */
public final class SpacingFactoryDefinition implements OpDefinition {
    public static final OpDefinition INSTANCE = new SpacingFactoryDefinition();

    private static final ResourceLocation FIX = id("fix");
    private static final ResourceLocation REVERT = id("revert");

    private static final OpFactorySchema SCHEMA = OpFactorySchema.builder()
            .parameter(OpFactoryParameter.rune("fix", FIX, 1, 1))
            .parameter(OpFactoryParameter.secretText("quantity", 1, Integer.MAX_VALUE))
            .parameter(OpFactoryParameter.rune("revert", REVERT, 0, Integer.MAX_VALUE))
            .parameter(OpFactoryParameter.shape("shape", 0, 1))
            .parameter(OpFactoryParameter.vector("vector", 0, 1))
            .queue("structure", "shape", "vector")
            .build();

    private static final OpFactoryBinder BINDER = new OpFactoryBinder(SCHEMA);

    private SpacingFactoryDefinition() {}

    @Override
    public ResourceLocation id() {
        return SpacingOp.ID;
    }

    @Override
    public List<OpInputMatcher> match() {
        return List.of(OpInputMatcher.rune("fix"), OpInputMatcher.secretText());
    }

    @Override
    public List<OpInputMatcher> accepted() {
        return List.of(
                OpInputMatcher.secretText(),
                OpInputMatcher.rune("revert"),
                OpInputMatcher.op(ShapeOp.class),
                OpInputMatcher.op(VectorOp.class),
                OpInputMatcher.rawGroup());
    }

    @Override
    public CompileResult<CompiledOp> compile(PositionedGlyph boundary,
                                             List<OpInput> matchedInputs,
                                             List<OpInput> inputs) {
        return compile(OpResolveContext.forPosition(boundary), boundary, matchedInputs, inputs);
    }

    @Override
    public CompileResult<CompiledOp> compile(OpResolveContext context,
                                             PositionedGlyph boundary,
                                             List<OpInput> matchedInputs,
                                             List<OpInput> inputs) {
        if (!canUseFactory(inputs)) {
            // Compatibility patch: old authored structures keep the legacy path.
            return SpacingOp.DEFINITION.compile(context, boundary, matchedInputs, inputs);
        }

        CompileResult<OpFactoryArguments> bound = BINDER.bind(inputs);
        if (bound instanceof CompileResult.Failure<OpFactoryArguments> failure) {
            return new CompileResult.Failure<>(failure.diagnostics());
        }

        CompileResult<SpacingFactoryBinding> binding =
                binding(((CompileResult.Success<OpFactoryArguments>) bound).value());
        if (binding instanceof CompileResult.Failure<SpacingFactoryBinding> failure) {
            return new CompileResult.Failure<>(failure.diagnostics());
        }

        return new CompileResult.Success<>(SpacingOp.fromFactory(
                boundary, matchedInputs, inputs,
                ((CompileResult.Success<SpacingFactoryBinding>) binding).value()));
    }

    private static CompileResult<SpacingFactoryBinding> binding(OpFactoryArguments arguments) {
        long quantity = 0L;
        for (OpFactoryArgument argument : arguments.all("quantity")) {
            SecretTextSymbol secret = SecretTextSymbol.fromId(
                    ((OpInput.Rune) argument.originalInput()).glyph().symbolId());
            if (secret == null) {
                return failure("invalid_spacing_quantity",
                        "Spacing quantity must be a secret-text rune");
            }
            SecretText type = secret.type();
            quantity += type.ordinal() + 1L;
        }
        if (quantity <= 0L) {
            return failure("missing_spacing_quantity",
                    "Spacing requires at least one secret-text rune");
        }
        if (quantity > Integer.MAX_VALUE) {
            return failure("spacing_quantity_too_large",
                    "Spacing quantity exceeds the supported limit");
        }

        boolean reverted = !arguments.all("revert").isEmpty();
        OpFactoryArgument shape = arguments.first("shape").orElse(null);
        OpFactoryArgument vector = arguments.first("vector").orElse(null);
        return new CompileResult.Success<>(new SpacingFactoryBinding(
                shape == null ? null : shape.originalInput(),
                shape == null ? null : shape.payload(),
                vector == null ? null : vector.originalInput(),
                vector == null ? null : vector.payload(),
                quantity, reverted));
    }

    private static boolean canUseFactory(List<OpInput> inputs) {
        List<GroupNode> rawGroups = rawGroups(inputs);
        if (rawGroups.stream().anyMatch(group ->
                OpFactoryMarkers.isIndexed(group.boundary().symbolId()))) {
            return true;
        }
        if (rawGroups.isEmpty()) return true;
        if (rawGroups.size() == 1 && looksLikeShapePayload(rawGroups.getFirst())) {
            return true;
        }
        return false;
    }

    private static List<GroupNode> rawGroups(List<OpInput> inputs) {
        List<GroupNode> groups = new ArrayList<>();
        for (OpInput input : inputs) {
            if (input instanceof OpInput.RawGroup raw) groups.add(raw.group());
        }
        return List.copyOf(groups);
    }

    /** A shape payload owns exactly one direct fix rune and no other direct rune. */
    private static boolean looksLikeShapePayload(GroupNode group) {
        if (!(group.body() instanceof SequenceNode sequence)) return false;
        int fixCount = 0;
        for (ArrayNode child : sequence.children()) {
            if (!(child instanceof SymbolNode symbol)) continue;
            if (!FIX.equals(symbol.glyph().symbolId())) return false;
            fixCount++;
        }
        return fixCount == 1;
    }

    private static ResourceLocation id(String path) {
        return ResourceLocation.fromNamespaceAndPath(Gyromancy.MODID, path);
    }

    private static <T> CompileResult<T> failure(String code, String message) {
        return new CompileResult.Failure<>(List.of(new CompileDiagnostic(code, message)));
    }
}
