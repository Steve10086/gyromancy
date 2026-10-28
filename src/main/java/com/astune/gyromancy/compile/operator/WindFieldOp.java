package com.astune.gyromancy.compile.operator;

import com.astune.gyromancy.Gyromancy;
import com.astune.gyromancy.api.element.ElementType;
import com.astune.gyromancy.api.field.FieldDirection;
import com.astune.gyromancy.api.field.MagicFieldShape;
import com.astune.gyromancy.api.field.RectangularFieldShape;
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
import com.astune.gyromancy.entity.field.MagicFieldEntity;
import com.astune.gyromancy.entity.field.WindFieldEntity;
import net.minecraft.resources.ResourceLocation;
import net.minecraft.world.level.Level;
import net.minecraft.world.phys.Vec3;

import java.util.ArrayList;
import java.util.Collection;
import java.util.List;

/** Creates a stationary wind field whose direction is authored by arrows. */
@RegisteredOp
public final class WindFieldOp extends FieldOp {
    public static final ResourceLocation ID = ResourceLocation.fromNamespaceAndPath(
            Gyromancy.MODID, "wind_field");
    private static final double DIRECTION_EPSILON = 1.0E-8;

    public static final OpDefinition DEFINITION = FactoryOpDefinition.create(ID,
            (context, boundary, matchedInputs, inputs, arguments) ->
                    WindFieldOp.create(boundary, matchedInputs, inputs, arguments));

    private final PositionedGlyph boundary;
    private final List<OpInput> matchedInputs;
    private final List<OpInput> inputs;
    private final PositionedGlyph windRune;
    private final List<OpInput.Rune> arrows;
    private final boolean reverted;
    private final int shapeIndex;

    private WindFieldOp(PositionedGlyph boundary, List<OpInput> matchedInputs,
                        ShapeOp shape, int shapeIndex, PositionedGlyph windRune,
                        List<OpInput.Rune> arrows, boolean reverted, List<OpInput> inputs) {
        super(ID, ElementType.WIND, boundary, matchedInputs, shape, inputs);
        this.boundary = boundary;
        this.matchedInputs = List.copyOf(matchedInputs);
        this.inputs = List.copyOf(inputs);
        this.windRune = windRune;
        this.arrows = List.copyOf(arrows);
        this.reverted = reverted;
        this.shapeIndex = shapeIndex;
    }

    @Override
    public FieldOp copyWithInputs(List<OpInput> inputs) {
        ShapeOp shape = shape();
        if (shapeIndex >= 0) {
            if (shapeIndex >= inputs.size()
                    || !(inputs.get(shapeIndex) instanceof OpInput.Op op)
                    || !(op.operator() instanceof ShapeOp replacement)) {
                throw new IllegalStateException("Wind field shape binding moved");
            }
            shape = replacement;
        }
        return new WindFieldOp(boundary, matchedInputs, shape, shapeIndex,
                windRune, arrows, reverted, inputs);
    }

    public static CompileResult<CompiledOp> create(PositionedGlyph boundary,
                                                    List<OpInput> matchedInputs,
                                                    List<OpInput> inputs,
                                                    OpFactoryArguments arguments) {
        OpFactoryArgument windArgument = arguments.first("wind").orElse(null);
        if (windArgument == null
                || !(windArgument.originalInput() instanceof OpInput.Rune wind)) {
            return new CompileResult.Failure<>(List.of(new CompileDiagnostic(
                    "missing_primary_element", "Wind fields require a wind rune")));
        }
        List<OpInput.Rune> arrows = new ArrayList<>();
        for (OpFactoryArgument argument : arguments.all("arrow")) {
            if (argument.originalInput() instanceof OpInput.Rune rune) arrows.add(rune);
        }
        if (arrows.isEmpty()) {
            return new CompileResult.Failure<>(List.of(new CompileDiagnostic(
                    "missing_wind_direction", "Wind fields require at least one arrow rune")));
        }
        boolean reverted = arguments.has("revert");
        try {
            // Validate the authored, compile-time direction now. Runtime
            // activation repeats the calculation against live glyphs.
            directionFor(boundary, arrows, reverted, null);
        } catch (IllegalArgumentException exception) {
            return new CompileResult.Failure<>(List.of(new CompileDiagnostic(
                    "invalid_wind_direction", exception.getMessage())));
        }
        OpFactoryArgument shapeArgument = arguments.first("shape").orElse(null);
        ShapeOp shape = null;
        int shapeIndex = -1;
        if (shapeArgument != null) {
            if (!(shapeArgument.compiled() instanceof ShapeOp selected)) {
                return new CompileResult.Failure<>(List.of(new CompileDiagnostic(
                        "invalid_wind_shape", "Wind field shape must be a ShapeOp")));
            }
            shape = selected;
            for (int index = 0; index < inputs.size(); index++) {
                if (inputs.get(index) == shapeArgument.originalInput()) {
                    shapeIndex = index;
                    break;
                }
            }
            if (shapeIndex < 0) {
                return new CompileResult.Failure<>(List.of(new CompileDiagnostic(
                        "invalid_wind_shape", "Wind field shape is missing from direct inputs")));
            }
        }
        return new CompileResult.Success<>(new WindFieldOp(
                boundary, matchedInputs, shape, shapeIndex, wind.glyph(),
                arrows, reverted, inputs));
    }

    @Override
    protected MagicFieldEntity create(Level level, Vec3 position) {
        return new WindFieldEntity(level, position, new RectangularFieldShape(),
                WindFieldEntity.DEFAULT_DIRECTION, WindFieldEntity.DEFAULT_ENERGY);
    }

    @Override
    protected MagicFieldEntity create(Level level, Vec3 position, MagicFieldShape shape) {
        return new WindFieldEntity(level, position, shape,
                WindFieldEntity.DEFAULT_DIRECTION, WindFieldEntity.DEFAULT_ENERGY);
    }

    @Override
    protected MagicFieldEntity create(Level level, Vec3 position, OpRuntimeContext context) {
        return new WindFieldEntity(level, position, new RectangularFieldShape(),
                directionFor(boundary, arrows, reverted, context), energyFor(context));
    }

    @Override
    protected MagicFieldEntity create(Level level, Vec3 position, MagicFieldShape shape,
                                      OpRuntimeContext context) {
        return new WindFieldEntity(level, position, shape,
                directionFor(boundary, arrows, reverted, context), energyFor(context));
    }

    /** The first wind implementation uses one unit of authored field energy. */
    protected double energyFor(OpRuntimeContext context) {
        return WindFieldEntity.DEFAULT_ENERGY;
    }

    @Override
    protected Collection<? extends EntityPayload> conditionalPayload() {
        return List.of();
    }

    @Override
    protected Collection<? extends EntityPayload> defaultPayload() {
        return List.of(new WindFieldPushOp());
    }

    public PositionedGlyph primaryRune() {
        return windRune;
    }

    public List<OpInput> matchedInputs() {
        return matchedInputs;
    }

    /** Computes the immutable field direction from authored/live arrow runes. */
    public static FieldDirection directionFor(PositionedGlyph boundary,
                                               List<OpInput.Rune> arrows,
                                               boolean reverted,
                                               OpRuntimeContext context) {
        Vec3 arrowVector = Vec3.ZERO;
        double arrowSizeSum = 0.0;
        for (OpInput.Rune rune : arrows) {
            PositionedGlyph glyph = context == null ? rune.glyph() : context.liveGlyph(rune.glyph());
            double size = glyph.length();
            if (!Double.isFinite(size) || size < 0.0) {
                throw new IllegalArgumentException("Wind arrow lengths must be finite and non-negative");
            }
            arrowSizeSum += size;
            Vec3 front = glyph.front();
            if (front != null && front.lengthSqr() >= DIRECTION_EPSILON) {
                arrowVector = arrowVector.add(front.normalize().scale(size));
            }
        }

        Vec3 normal = boundary == null ? new Vec3(0.0, 1.0, 0.0)
                : context == null ? boundary.surface().normal() : context.normalFor(boundary);
        double liftDirection = normal != null && normal.y < -0.999 ? -1.0 : 1.0;
        Vec3 direction = MomentumOp.withUpwardComponent(arrowVector, arrowSizeSum, liftDirection);
        if (reverted) direction = direction.scale(-1.0);
        if (direction.lengthSqr() < DIRECTION_EPSILON) {
            throw new IllegalArgumentException("Wind arrows must produce a non-zero direction");
        }
        return new FieldDirection(direction, 0.0F);
    }
}
