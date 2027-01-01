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
import com.astune.gyromancy.entity.field.MagicFieldEntity;
import com.astune.gyromancy.entity.field.ManaFieldEntity;
import net.minecraft.resources.ResourceLocation;
import net.minecraft.world.level.Level;
import net.minecraft.world.phys.Vec3;

import java.util.Collection;
import java.util.List;

/**
 * Stationary mana-retention field bound to {@code mana} + {@code curl}.
 * Accepts an optional {@link ShapeOp} subgroup and suppresses natural mana decay
 * inside its shape while keeping diffusion active.
 */
@RegisteredOp
public final class ManaFieldOp extends FieldOp {
    public static final ResourceLocation ID =
            ResourceLocation.fromNamespaceAndPath(Gyromancy.MODID, "mana_field");
    public static final double EXEMPTION_ASYMPTOTE = 100_000.0;
    private static final double NORMAL_EPSILON = 1.0E-8;

    /**
     * Computes the mana decay-exemption ceiling from the field's average mana density:
     * {@code 100000 * (1 - exp(-average_mana))}.
     */
    public static long exemptionCapForAverageMana(double averageMana) {
        if (!Double.isFinite(averageMana) || averageMana <= 0.0) return 0L;
        return (long) Math.floor(EXEMPTION_ASYMPTOTE * (1.0 - Math.exp(-averageMana)));
    }

    public static final OpDefinition DEFINITION = FactoryOpDefinition.create(ID,
            (context, boundary, matchedInputs, inputs, arguments) ->
                    ManaFieldOp.create(boundary, matchedInputs, inputs, arguments));

    private final PositionedGlyph boundary;
    private final List<OpInput> matchedInputs;
    private final PositionedGlyph manaRune;
    private final int shapeIndex;

    private ManaFieldOp(PositionedGlyph boundary, List<OpInput> matchedInputs,
                        ShapeOp shape, int shapeIndex, PositionedGlyph manaRune,
                        List<OpInput> inputs) {
        super(ID, ElementType.MANA, boundary, matchedInputs, shape, inputs);
        this.boundary = boundary;
        this.matchedInputs = List.copyOf(matchedInputs);
        this.manaRune = manaRune;
        this.shapeIndex = shapeIndex;
    }

    @Override
    public FieldOp copyWithInputs(List<OpInput> inputs) {
        ShapeOp shape = shape();
        if (shapeIndex >= 0) {
            if (shapeIndex >= inputs.size()
                    || !(inputs.get(shapeIndex) instanceof OpInput.Op op)
                    || !(op.operator() instanceof ShapeOp replacement)) {
                throw new IllegalStateException("Mana field shape binding moved");
            }
            shape = replacement;
        }
        return new ManaFieldOp(boundary, matchedInputs, shape, shapeIndex, manaRune, inputs);
    }

    public static CompileResult<CompiledOp> create(PositionedGlyph boundary,
                                                   List<OpInput> matchedInputs,
                                                   List<OpInput> inputs,
                                                   OpFactoryArguments arguments) {
        OpFactoryArgument manaArgument = arguments.first("mana").orElse(null);
        if (manaArgument == null || !(manaArgument.originalInput() instanceof OpInput.Rune mana)) {
            return new CompileResult.Failure<>(List.of(new CompileDiagnostic(
                    "missing_primary_element", "Mana field requires a mana rune")));
        }
        OpFactoryArgument shapeArgument = arguments.first("shape").orElse(null);
        ShapeOp shape = null;
        int shapeIndex = -1;
        if (shapeArgument != null) {
            if (!(shapeArgument.compiled() instanceof ShapeOp selected)) {
                return new CompileResult.Failure<>(List.of(new CompileDiagnostic(
                        "invalid_field_shape", "Mana field shape must be a ShapeOp")));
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
                        "invalid_field_shape", "Mana field shape is missing from direct inputs")));
            }
        }
        return rejectUnsupportedInputs(
                new ManaFieldOp(boundary, matchedInputs, shape, shapeIndex, mana.glyph(), inputs),
                inputs);
    }

    @Override
    protected MagicFieldEntity create(Level level, Vec3 position) {
        return new ManaFieldEntity(level, position, new RectangularFieldShape(),
                ManaFieldEntity.DEFAULT_DIRECTION, ManaFieldEntity.DEFAULT_ENERGY);
    }

    @Override
    protected MagicFieldEntity create(Level level, Vec3 position, MagicFieldShape shape) {
        return new ManaFieldEntity(level, position, shape,
                ManaFieldEntity.DEFAULT_DIRECTION, ManaFieldEntity.DEFAULT_ENERGY);
    }

    @Override
    protected MagicFieldEntity create(Level level, Vec3 position, OpRuntimeContext context) {
        return new ManaFieldEntity(level, position, new RectangularFieldShape(),
                directionFor(context), ManaFieldEntity.DEFAULT_ENERGY);
    }

    @Override
    protected MagicFieldEntity create(Level level, Vec3 position, MagicFieldShape shape,
                                      OpRuntimeContext context) {
        return new ManaFieldEntity(level, position, shape,
                directionFor(context), ManaFieldEntity.DEFAULT_ENERGY);
    }

    private FieldDirection directionFor(OpRuntimeContext context) {
        Vec3 normal = context == null ? null : context.normalFor(boundary);
        if (normal == null || !Double.isFinite(normal.x) || !Double.isFinite(normal.y)
                || !Double.isFinite(normal.z) || normal.lengthSqr() < NORMAL_EPSILON) {
            return ManaFieldEntity.DEFAULT_DIRECTION;
        }
        return new FieldDirection(normal.normalize(), 0.0F);
    }

    @Override
    protected Collection<? extends EntityPayload> conditionalPayload() {
        return List.of();
    }

    @Override
    protected Collection<? extends EntityPayload> defaultPayload() {
        return List.of();
    }

    public PositionedGlyph primaryRune() {
        return manaRune;
    }

    public List<OpInput> matchedInputs() {
        return matchedInputs;
    }
}
