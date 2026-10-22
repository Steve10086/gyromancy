package com.astune.gyromancy.compile.position;

import com.astune.gyromancy.Gyromancy;
import com.astune.gyromancy.api.geometry.SurfaceFrame;
import com.astune.gyromancy.api.symbol.PositionedGlyph;
import com.astune.gyromancy.array.compile.CompileDiagnostic;
import com.astune.gyromancy.array.compile.CompileResult;
import com.astune.gyromancy.array.compile.LocalCompileContext;
import com.astune.gyromancy.array.compile.LocalCompileResult;
import com.astune.gyromancy.array.compile.OpDefinition;
import com.astune.gyromancy.array.compile.OpInput;
import com.astune.gyromancy.array.compile.OpInputMatcher;
import com.astune.gyromancy.array.compile.PositionCompiler;
import com.astune.gyromancy.compile.operator.CompiledOp;
import com.astune.gyromancy.compile.operator.OpResolveContext;
import com.astune.gyromancy.symbol.SymbolCatalog;
import net.minecraft.resources.ResourceLocation;
import net.minecraft.world.phys.Vec3;

import java.util.ArrayList;
import java.util.List;

/**
 * Forwards every inner position unchanged and replaces its direction with the
 * source array's current facing.
 *
 * <p>This is a position provider, not a placement consumer: the actual
 * positions still come from the nested PositionOps, and the provider alone
 * decides that all of them face the source array.</p>
 */
public final class EngagingOp extends PositionOp {
    public static final ResourceLocation ID =
            ResourceLocation.fromNamespaceAndPath(Gyromancy.MODID, "engaging");
    private static final ResourceLocation ENGAGING_SYMBOL =
            ResourceLocation.fromNamespaceAndPath(Gyromancy.MODID, "engaging");
    /**
     * Built lazily: {@link PositionOpDefinitions} creates this definition, so
     * a static compiler here would recurse into its own class initialization.
     */
    private static final class CompilerHolder {
        private static final PositionCompiler INSTANCE =
                new PositionCompiler(PositionOpDefinitions.definitions());
    }

    public static final OpDefinition DEFINITION = new OpDefinition() {
        @Override
        public ResourceLocation id() {
            return ID;
        }

        @Override
        public List<OpInputMatcher> match() {
            return List.of(OpInputMatcher.rune("engaging"));
        }

        @Override
        public List<OpInputMatcher> accepted() {
            return List.of(
                    OpInputMatcher.op(PositionOp.class),
                    OpInputMatcher.rawGroup(),
                    OpInputMatcher.rune("revert"));
        }

        @Override
        public CompileResult<CompiledOp> compile(PositionedGlyph boundary,
                                                  List<OpInput> matchedInputs,
                                                  List<OpInput> inputs) {
            return compile(OpResolveContext.forPosition(boundary), boundary,
                    matchedInputs, inputs);
        }

        @Override
        public CompileResult<CompiledOp> compile(OpResolveContext context,
                PositionedGlyph boundary, List<OpInput> matchedInputs,
                List<OpInput> inputs) {
            CompileResult<List<OpInput.Op>> compiled = PositionInputCompiler.compileGroups(
                    inputs, CompilerHolder.INSTANCE, OpResolveContext.forPosition(boundary));
            if (compiled instanceof CompileResult.Failure<List<OpInput.Op>> failure) {
                return new CompileResult.Failure<>(failure.diagnostics());
            }

            List<OpInput> resolved = new ArrayList<>();
            boolean reverted = false;
            for (OpInput input : inputs) {
                if (input instanceof OpInput.Rune rune) {
                    if ("engaging".equals(rune.symbolName())) continue;
                    if ("revert".equals(rune.symbolName())) reverted = true;
                    resolved.add(input);
                }
            }
            resolved.addAll(((CompileResult.Success<List<OpInput.Op>>) compiled).value());
            if (resolved.stream().noneMatch(input -> input instanceof OpInput.Op op
                    && op.operator() instanceof PositionOp)) {
                return new CompileResult.Failure<>(List.of(new CompileDiagnostic(
                        "missing_engaging_source",
                        "Engaging requires at least one nested position group")));
            }
            return new CompileResult.Success<>(new EngagingOp(
                    boundary, matchedInputs, resolved, reverted));
        }
    };

    private final List<OpInput> matchedInputs;
    private final boolean reverted;

    private EngagingOp(PositionedGlyph boundary, List<OpInput> matchedInputs,
                       List<OpInput> inputs, boolean reverted) {
        super(ID, boundary, inputs, SymbolCatalog.glyphColorFor(ENGAGING_SYMBOL));
        this.matchedInputs = List.copyOf(matchedInputs);
        this.reverted = reverted;
    }

    @Override
    protected List<PositionValue> providePositions(PositionContext context) {
        PositionContext effective = context == null ? PositionContext.EMPTY : context;
        Vec3 facing = unit(reference(effective).frame().normal());
        if (facing.lengthSqr() < 1.0E-8) {
            facing = unit(effective.facing());
        }
        if (facing.lengthSqr() < 1.0E-8) {
            facing = new Vec3(0.0, 0.0, 1.0);
        }
        Vec3 direction = reverted ? facing.scale(-1.0) : facing;

        List<PositionValue> result = new ArrayList<>();
        for (OpInput input : inputs()) {
            if (!(input instanceof OpInput.Op op)
                    || !(op.operator() instanceof PositionOp position)) continue;
            for (PositionValue value : position.provide(effective)) {
                result.add(new PositionValue(value.position(), direction));
            }
        }
        return List.copyOf(result);
    }

    @Override
    public LocalCompileResult localCompile(LocalCompileContext context) {
        List<OpInput> materialized = new ArrayList<>(inputs().size());
        for (OpInput input : inputs()) materialized.add(context.materialize(input));
        return LocalCompileResult.success(copy(materialized));
    }

    @Override
    public EngagingOp copyWithInputs(List<OpInput> inputs) {
        return copy(inputs);
    }

    private EngagingOp copy(List<OpInput> inputs) {
        boolean reverted = inputs.stream()
                .filter(OpInput.Rune.class::isInstance)
                .map(OpInput.Rune.class::cast)
                .anyMatch(rune -> "revert".equals(rune.symbolName()));
        return new EngagingOp(boundary(), matchedInputs, inputs, reverted);
    }

    private static PositionContext.Reference reference(PositionContext context) {
        return context.live().or(() -> context.activation()).or(() -> context.compile())
                .orElseGet(() -> new PositionContext.Reference(
                        SurfaceFrame.facing(Vec3.ZERO,
                                new Vec3(0.0, 0.0, 1.0), new Vec3(0.0, 1.0, 0.0)),
                        Vec3.ZERO));
    }

    private static Vec3 unit(Vec3 vector) {
        return vector == null || !Double.isFinite(vector.x) || !Double.isFinite(vector.y)
                || !Double.isFinite(vector.z) || vector.lengthSqr() < 1.0E-8
                ? Vec3.ZERO : vector.normalize();
    }
}
