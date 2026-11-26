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
import com.astune.gyromancy.array.compile.OpInput;
import com.astune.gyromancy.array.compile.RegisteredOp;
import com.astune.gyromancy.array.compile.opfactory.FactoryOpDefinition;
import com.astune.gyromancy.array.compile.opfactory.OpFactoryArgument;
import com.astune.gyromancy.array.compile.opfactory.OpFactoryArguments;
import com.astune.gyromancy.array.runtime.OpRuntimeContext;
import com.astune.gyromancy.entity.field.AggregationFieldEntity;
import com.astune.gyromancy.entity.field.MagicFieldEntity;
import net.minecraft.resources.ResourceLocation;
import net.minecraft.world.level.Level;
import net.minecraft.world.phys.Vec3;

import java.util.Collection;
import java.util.List;

/**
 * Stationary earth aggregation field registered to {@code earth} + {@code drain}
 * and accepting exactly one {@link ShapeOp} subgroup.
 */
@RegisteredOp
public final class AggregationFieldOp extends FieldOp {
    public static final ResourceLocation ID =
            ResourceLocation.fromNamespaceAndPath(Gyromancy.MODID, "aggregation_field");
    private static final double NORMAL_EPSILON = 1.0E-8;

    public static final OpDefinition DEFINITION = FactoryOpDefinition.create(ID,
            (context, boundary, matchedInputs, inputs, arguments) ->
                    AggregationFieldOp.create(boundary, matchedInputs, inputs, arguments));

    private final PositionedGlyph boundary;
    private final List<OpInput> matchedInputs;
    private final PositionedGlyph earthRune;
    private final int shapeIndex;
    private final boolean engaging;

    private AggregationFieldOp(PositionedGlyph boundary, List<OpInput> matchedInputs,
                               ShapeOp shape, int shapeIndex, PositionedGlyph earthRune,
                               boolean engaging, List<OpInput> inputs) {
        super(ID, ElementType.EARTH, boundary, matchedInputs, shape, inputs);
        this.boundary = boundary;
        this.matchedInputs = List.copyOf(matchedInputs);
        this.earthRune = earthRune;
        this.shapeIndex = shapeIndex;
        this.engaging = engaging;
    }

    @Override
    public FieldOp copyWithInputs(List<OpInput> inputs) {
        ShapeOp shape = shape();
        if (shapeIndex >= 0) {
            if (shapeIndex >= inputs.size()
                    || !(inputs.get(shapeIndex) instanceof OpInput.Op op)
                    || !(op.operator() instanceof ShapeOp replacement)) {
                throw new IllegalStateException("Aggregation field shape binding moved");
            }
            shape = replacement;
        }
        return new AggregationFieldOp(boundary, matchedInputs, shape, shapeIndex, earthRune, engaging, inputs);
    }

    public static CompileResult<CompiledOp> create(PositionedGlyph boundary,
                                                   List<OpInput> matchedInputs,
                                                   List<OpInput> inputs,
                                                   OpFactoryArguments arguments) {
        OpFactoryArgument earthArgument = arguments.first("earth").orElse(null);
        if (earthArgument == null || !(earthArgument.originalInput() instanceof OpInput.Rune earth)) {
            return new CompileResult.Failure<>(List.of(new CompileDiagnostic(
                    "missing_primary_element", "Aggregation field requires an earth rune")));
        }
        OpFactoryArgument shapeArgument = arguments.first("shape").orElse(null);
        if (shapeArgument == null || !(shapeArgument.compiled() instanceof ShapeOp selected)) {
            return new CompileResult.Failure<>(List.of(new CompileDiagnostic(
                    "invalid_field_shape", "Aggregation field requires exactly one shape subgroup")));
        }
        int shapeIndex = -1;
        for (int index = 0; index < inputs.size(); index++) {
            if (inputs.get(index) == shapeArgument.originalInput()) {
                shapeIndex = index;
                break;
            }
        }
        if (shapeIndex < 0) {
            return new CompileResult.Failure<>(List.of(new CompileDiagnostic(
                    "invalid_field_shape", "Aggregation field shape is missing from direct inputs")));
        }
        return new CompileResult.Success<>(new AggregationFieldOp(
                boundary, matchedInputs, selected, shapeIndex, earth.glyph(),
                arguments.has("engaging"), inputs));
    }

    @Override
    protected MagicFieldEntity create(Level level, Vec3 position) {
        return new AggregationFieldEntity(level, position, new RectangularFieldShape(),
                AggregationFieldEntity.DEFAULT_DIRECTION, AggregationFieldEntity.DEFAULT_ENERGY);
    }

    @Override
    protected MagicFieldEntity create(Level level, Vec3 position, MagicFieldShape shape) {
        return new AggregationFieldEntity(level, position, shape,
                AggregationFieldEntity.DEFAULT_DIRECTION, AggregationFieldEntity.DEFAULT_ENERGY);
    }

    @Override
    protected MagicFieldEntity create(Level level, Vec3 position, MagicFieldShape shape,
                                      OpRuntimeContext context) {
        return new AggregationFieldEntity(level, position, shape,
                directionFor(context), AggregationFieldEntity.DEFAULT_ENERGY);
    }

    private FieldDirection directionFor(OpRuntimeContext context) {
        Vec3 normal = context == null ? null : context.normalFor(boundary);
        if (normal == null || !Double.isFinite(normal.x) || !Double.isFinite(normal.y)
                || !Double.isFinite(normal.z) || normal.lengthSqr() < NORMAL_EPSILON) {
            return AggregationFieldEntity.DEFAULT_DIRECTION;
        }
        return new FieldDirection(normal.normalize(), 0.0F);
    }

    @Override
    protected Collection<? extends EntityPayload> conditionalPayload() {
        if (!engaging) return List.of();
        return List.of(new ElementConversionOp(ElementType.EARTH, ELEMENT_EXCHANGE_INTERVAL));
    }

    @Override
    protected Collection<? extends EntityPayload> defaultPayload() {
        return List.of(new AggregationFieldWorkOp());
    }

    public PositionedGlyph primaryRune() {
        return earthRune;
    }

    public List<OpInput> matchedInputs() {
        return matchedInputs;
    }
}
