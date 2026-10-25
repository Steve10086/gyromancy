package com.astune.gyromancy.compile.operator;

import com.astune.gyromancy.Gyromancy;
import com.astune.gyromancy.api.geometry.SurfaceFrame;
import com.astune.gyromancy.api.symbol.PositionedGlyph;
import com.astune.gyromancy.api.symbol.SymbolRole;
import com.astune.gyromancy.array.compile.CompileResult;
import com.astune.gyromancy.array.compile.OpDefinition;
import com.astune.gyromancy.array.compile.OpInput;
import com.astune.gyromancy.array.compile.OpInputMatcher;
import com.astune.gyromancy.array.compile.PositionCompiler;
import com.astune.gyromancy.array.compile.RegisteredOp;
import com.astune.gyromancy.array.runtime.OpRuntimeContext;
import com.astune.gyromancy.api.effect.MagicEffect;
import com.astune.gyromancy.compile.position.PositionContext;
import com.astune.gyromancy.compile.position.PositionInputCompiler;
import com.astune.gyromancy.compile.position.PositionOp;
import com.astune.gyromancy.compile.position.PositionOpDefinitions;
import com.astune.gyromancy.compile.position.PositionValue;
import com.astune.gyromancy.symbol.SymbolCatalog;
import net.minecraft.resources.ResourceLocation;
import net.minecraft.util.RandomSource;
import net.minecraft.world.phys.Vec3;

import java.util.ArrayList;
import java.util.List;
import java.util.Optional;

/** Aggregates placements supplied by direct arrows and compiled position groups. */
@RegisteredOp
public final class PlacementEmitOp extends EmitOp {
    public static final ResourceLocation ID =
            ResourceLocation.fromNamespaceAndPath(Gyromancy.MODID, "placement_emit");
    private static final ResourceLocation ENTRY_SYMBOL =
            ResourceLocation.fromNamespaceAndPath(Gyromancy.MODID, "split");
    private static final PositionCompiler POSITION_COMPILER =
            new PositionCompiler(PositionOpDefinitions.definitions());

    public static final OpDefinition DEFINITION = new OpDefinition() {
        @Override
        public ResourceLocation id() {
            return ID;
        }

        @Override
        public List<OpInputMatcher> match() {
            return List.of(OpInputMatcher.rune("split"));
        }

        @Override
        public List<OpInputMatcher> accepted() {
            return List.of(
                    OpInputMatcher.rune("arrow"),
                    OpInputMatcher.rune("arrow_up"),
                    OpInputMatcher.rune("loop"),
                    OpInputMatcher.op(PositionOp.class),
                    OpInputMatcher.rawGroup(SymbolRole.OUTER_CIRCLE));
        }

        @Override
        public CompileResult<CompiledOp> compile(PositionedGlyph boundary,
                                                 List<OpInput> matchedInputs,
                                                 List<OpInput> inputs) {
            return compile(OpResolveContext.forPosition(boundary),
                    boundary, matchedInputs, inputs);
        }

        @Override
        public CompileResult<CompiledOp> compile(OpResolveContext context,
                PositionedGlyph boundary, List<OpInput> matchedInputs, List<OpInput> inputs) {
            CompileResult<List<OpInput.Op>> compiledPositions = PositionInputCompiler.compileGroups(
                    inputs, POSITION_COMPILER,
                    OpResolveContext.forPosition(boundary));
            if (compiledPositions instanceof CompileResult.Failure<List<OpInput.Op>> failure) {
                return new CompileResult.Failure<>(failure.diagnostics());
            }

            List<OpInput> resolvedInputs = new ArrayList<>();
            boolean dynamic = false;
            for (OpInput input : inputs) {
                if (input instanceof OpInput.RawGroup
                        || input instanceof OpInput.Op op
                        && op.operator() instanceof PositionOp) continue;
                if (input instanceof OpInput.Rune rune
                        && "loop".equals(rune.symbolName())) {
                    dynamic = true;
                }
                resolvedInputs.add(input);
            }
            resolvedInputs.addAll(((CompileResult.Success<List<OpInput.Op>>) compiledPositions).value());
            return new CompileResult.Success<>(new PlacementEmitOp(
                    boundary, matchedInputs, resolvedInputs, dynamic));
        }
    };

    private final boolean dynamic;

    private PlacementEmitOp(PositionedGlyph boundary, List<OpInput> matchedInputs,
                            List<OpInput> inputs, boolean dynamic) {
        super(ID, boundary, matchedInputs, inputs);
        this.dynamic = dynamic;
    }

    /** Whether the placement uses the source frame normal for its initial orientation. */
    public boolean dynamic() {
        return dynamic;
    }

    @Override
    public PlacementEmitOp copyWithInputs(List<OpInput> inputs) {
        boolean dynamic = inputs.stream()
                .filter(OpInput.Rune.class::isInstance)
                .map(OpInput.Rune.class::cast)
                .anyMatch(rune -> "loop".equals(rune.symbolName()));
        return new PlacementEmitOp(boundary(), matchedInputs(), inputs, dynamic);
    }

    @Override
    public List<Emission> transformEmissions(List<Emission> emissions,
                                             OpRuntimeContext context) {
        List<OpInput.Rune> arrows = inputs().stream()
                .filter(OpInput.Rune.class::isInstance)
                .map(OpInput.Rune.class::cast)
                .filter(rune -> rune.symbolName().equals("arrow")
                        || rune.symbolName().equals("arrow_up"))
                .toList();
        List<PositionOp> positions = inputs().stream()
                .filter(OpInput.Op.class::isInstance)
                .map(OpInput.Op.class::cast)
                .map(OpInput.Op::operator)
                .filter(PositionOp.class::isInstance)
                .map(PositionOp.class::cast)
                .toList();
        if (emissions.isEmpty() || boundary() == null
                || (arrows.isEmpty() && positions.isEmpty())) {
            return List.copyOf(emissions);
        }

        PositionedGlyph liveBoundary = context == null
                ? boundary() : context.liveGlyph(boundary());
        double radius = radius(liveBoundary);
        List<Emission> placed = new ArrayList<>(emissions.size()
                * Math.max(1, arrows.size() + positions.size()));
        for (Emission emission : emissions) {
            Vec3 origin = context != null && context.emissionOrigin() != null
                    ? context.emissionOrigin() : emission.position();
            PositionContext positionContext = positionContext(context, origin, emission);

            for (OpInput.Rune arrow : arrows) {
                PositionedGlyph glyph = context == null
                        ? arrow.glyph() : context.liveGlyph(arrow.glyph());
                Vec3 direction = direction(arrow.symbolName(), glyph, context);
                double speed = Math.max(0.0, glyph.length());
                placed.add(emission
                        .withPosition(origin.add(direction.scale(radius)))
                        .withVelocity(direction.scale(speed), speed, true));
            }

            if (!positions.isEmpty()) {
                for (PositionOp position : positions) {
                    for (PositionOp instance : position.instantiate(positionContext)) {
                        Optional<PositionValue> provided = instance.provide(positionContext);
                        if (provided.isEmpty()) continue;
                        PositionValue value = provided.get();
                        Vec3 direction = value.direction();
                        double speed = direction.length();
                        boolean hasMotion = direction.lengthSqr() >= 1.0E-8;
                        placed.add(emission.withPosition(value.position())
                                .withVelocity(direction, speed, hasMotion)
                                .withPayload(new PlacementDirectionPayload(instance)));
                    }
                }
            }
        }
        return List.copyOf(placed);
    }

    private PositionContext positionContext(OpRuntimeContext context, Vec3 emissionOrigin,
                                            Emission emission) {
        PositionedGlyph compileGlyph = context != null && context.arrayRootGlyph() != null
                ? context.arrayRootGlyph() : boundary();
        SurfaceFrame compileFrame = context == null ? boundary().surface() : context.compileFrame();
        if (compileFrame == null) compileFrame = compileGlyph.surface();

        SurfaceFrame activationFrame = context != null && context.activationFrame() != null
                ? context.activationFrame() : compileFrame;
        Vec3 activationOrigin = context != null && context.origin() != null
                ? context.origin()
                : context == null ? boundary().center() : context.positionFor(boundary());

        SurfaceFrame liveFrame = context == null
                ? boundary().surface() : context.frameFor(boundary());
        Vec3 liveOrigin = emissionOrigin != null ? emissionOrigin
                : context == null ? boundary().center() : context.positionFor(boundary());

        long tick = context != null && context.level() != null
                ? context.level().getGameTime() : 0L;
        PositionedGlyph liveGlyph = context == null
                ? compileGlyph : context.liveGlyph(compileGlyph);
        double arraySize = Math.max(liveGlyph.length(), liveGlyph.width());
        Vec3 arrayOrigin = context != null && context.array() != null
                ? context.array().rootCircleGlyph().center() : liveGlyph.center();
        Vec3 velocity = emission == null ? Vec3.ZERO : emission.velocity();
        Vec3 facing = liveFrame.normal();
        double gravity = 0.0;
        if (context != null && context.parent() instanceof MagicEffect effect) {
            gravity = effect.gravity();
            if (effect.entity() != null) facing = effect.entity().getLookAngle();
        }
        RandomSource random = context != null && context.level() != null
                ? context.level().getRandom() : RandomSource.create();
        return new PositionContext(
                new PositionContext.Reference(compileFrame, compileGlyph.center()),
                new PositionContext.Reference(activationFrame, activationOrigin),
                new PositionContext.Reference(liveFrame, liveOrigin), tick,
                arraySize, arrayOrigin, velocity, facing, gravity, random, liveOrigin,
                context == null ? null : context.level());
    }

    private Vec3 direction(String symbolName, PositionedGlyph glyph,
                           OpRuntimeContext context) {
        if ("arrow_up".equals(symbolName)) {
            Vec3 normal = context == null
                    ? boundary().surface().normal()
                    : context.frameFor(boundary()).normal();
            return unit(normal);
        }
        return unit(glyph.front());
    }

    private static Vec3 unit(Vec3 vector) {
        return vector == null || vector.lengthSqr() < 1.0E-8
                ? Vec3.ZERO : vector.normalize();
    }

    public static double radius(PositionedGlyph circle) {
        double area = Math.max(0.0, circle.length() * circle.width());
        return Math.sqrt(area) * 0.5;
    }

    @Override
    public int color() {
        return SymbolCatalog.glyphColorFor(ENTRY_SYMBOL);
    }
}
