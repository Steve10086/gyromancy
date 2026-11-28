package com.astune.gyromancy.compile.operator;

import com.astune.gyromancy.Gyromancy;
import com.astune.gyromancy.api.geometry.SurfaceFrame;
import com.astune.gyromancy.api.symbol.PositionedGlyph;
import com.astune.gyromancy.array.compile.CompileDiagnostic;
import com.astune.gyromancy.array.compile.CompileResult;
import com.astune.gyromancy.array.compile.OpDefinition;
import com.astune.gyromancy.array.compile.opfactory.FactoryOpDefinition;
import com.astune.gyromancy.array.compile.opfactory.OpFactoryArgument;
import com.astune.gyromancy.array.compile.opfactory.OpFactoryArguments;
import com.astune.gyromancy.array.compile.OpInput;
import com.astune.gyromancy.array.compile.RegisteredOp;
import com.astune.gyromancy.array.runtime.OpRuntimeContext;
import com.astune.gyromancy.api.effect.MagicEffect;
import com.astune.gyromancy.compile.position.PositionContext;
import com.astune.gyromancy.compile.position.PositionOp;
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

    public static final OpDefinition DEFINITION = FactoryOpDefinition.create(ID,
            (context, boundary, matchedInputs, inputs, arguments) ->
                    PlacementEmitOp.create(boundary, matchedInputs, inputs, arguments));

    private static CompileResult<CompiledOp> create(PositionedGlyph boundary,
                                                    List<OpInput> matchedInputs,
                                                    List<OpInput> inputs,
                                                    OpFactoryArguments arguments) {
        List<PositionOp> positions = new ArrayList<>();
        for (OpFactoryArgument argument : arguments.all("positions")) {
            if (!(argument.compiled() instanceof PositionOp position)) {
                return new CompileResult.Failure<>(List.of(new CompileDiagnostic(
                        "invalid_placement_position",
                        "Factory position parameter did not compile as a PositionOp")));
            }
            positions.add(position);
        }

        List<OpInput> resolvedInputs = List.copyOf(inputs);
        List<OpInput.Rune> arrows = new ArrayList<>();
        for (String name : List.of("arrow", "arrow_up")) {
            for (OpFactoryArgument argument : arguments.all(name)) {
                if (argument.originalInput() instanceof OpInput.Rune rune) arrows.add(rune);
            }
        }
        List<Integer> positionIndices = indicesOfOperators(resolvedInputs, positions);
        List<Integer> arrowIndices = indicesOf(resolvedInputs, arrows);
        return new CompileResult.Success<>(new PlacementEmitOp(
                boundary, matchedInputs, resolvedInputs, arrows, positions,
                positionIndices, arrowIndices, arguments.has("loop")));
    }

    private static List<Integer> indicesOfOperators(List<OpInput> inputs,
                                                    List<PositionOp> positions) {
        List<Integer> indices = new ArrayList<>();
        for (PositionOp position : positions) {
            int index = -1;
            for (int i = 0; i < inputs.size(); i++) {
                if (inputs.get(i) instanceof OpInput.Op op
                        && op.operator() == position) {
                    index = i;
                    break;
                }
            }
            indices.add(index);
        }
        return List.copyOf(indices);
    }

    private static List<Integer> indicesOf(List<OpInput> inputs, List<? extends OpInput> targets) {
        List<Integer> indices = new ArrayList<>();
        for (OpInput target : targets) {
            int index = -1;
            for (int i = 0; i < inputs.size(); i++) {
                if (inputs.get(i) == target) {
                    index = i;
                    break;
                }
            }
            indices.add(index);
        }
        return List.copyOf(indices);
    }

    private final List<OpInput.Rune> arrows;
    private final List<PositionOp> positions;
    private final List<Integer> positionIndices;
    private final List<Integer> arrowIndices;
    private final boolean dynamic;

    private PlacementEmitOp(PositionedGlyph boundary, List<OpInput> matchedInputs,
                            List<OpInput> inputs, List<OpInput.Rune> arrows,
                            List<PositionOp> positions, List<Integer> positionIndices,
                            List<Integer> arrowIndices, boolean dynamic) {
        super(ID, boundary, matchedInputs, inputs);
        this.arrows = List.copyOf(arrows);
        this.positions = List.copyOf(positions);
        this.positionIndices = List.copyOf(positionIndices);
        this.arrowIndices = List.copyOf(arrowIndices);
        this.dynamic = dynamic;
    }

    /** Whether the placement uses the source frame normal for its initial orientation. */
    public boolean dynamic() {
        return dynamic;
    }

    @Override
    public PlacementEmitOp copyWithInputs(List<OpInput> inputs) {
        List<PositionOp> positions = new ArrayList<>(positionIndices.size());
        for (int index : positionIndices) {
            if (index < 0 || index >= inputs.size()
                    || !(inputs.get(index) instanceof OpInput.Op op)
                    || !(op.operator() instanceof PositionOp position)) {
                throw new IllegalStateException("Placement position binding moved");
            }
            positions.add(position);
        }
        List<OpInput.Rune> arrows = new ArrayList<>(arrowIndices.size());
        for (int index : arrowIndices) {
            if (index < 0 || index >= inputs.size()
                    || !(inputs.get(index) instanceof OpInput.Rune rune)) {
                throw new IllegalStateException("Placement arrow binding moved");
            }
            arrows.add(rune);
        }
        return new PlacementEmitOp(boundary(), matchedInputs(), inputs, arrows,
                positions, positionIndices, arrowIndices, dynamic);
    }

    @Override
    public List<Emission> transformEmissions(List<Emission> emissions,
                                             OpRuntimeContext context) {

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
                        Vec3 direction = unit(value.direction());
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
