package com.astune.gyromancy.entity.field;

import com.astune.gyromancy.api.element.ElementEquilibriumSource;
import com.astune.gyromancy.api.element.ElementType;
import com.astune.gyromancy.api.field.CircularFieldShape;
import com.astune.gyromancy.api.field.FieldDirection;
import com.astune.gyromancy.api.field.MagicFieldShape;
import com.astune.gyromancy.api.field.RectangularFieldShape;
import com.astune.gyromancy.registry.ModEntities;
import net.minecraft.core.BlockPos;
import net.minecraft.nbt.CompoundTag;
import net.minecraft.world.entity.EntityType;
import net.minecraft.world.level.Level;
import net.minecraft.world.phys.AABB;
import net.minecraft.world.phys.Vec3;

import java.util.List;
import java.util.OptionalLong;

/**
 * A stationary mana-retention field that reduces natural {@link ElementType#MANA}
 * decay inside its shape to zero while preserving below-equilibrium recovery and
 * inter-cell diffusion.
 */
public final class ManaFieldEntity extends MagicFieldEntity implements ElementEquilibriumSource {
    private static final String RECTANGULAR_SHAPE = "rectangular";
    private static final String CIRCULAR_SHAPE = "circular";
    private static final String SHAPE_TYPE = "Type";
    private static final String SHAPE_LENGTH = "Length";
    private static final String SHAPE_WIDTH = "Width";
    private static final String SHAPE_HEIGHT = "Height";

    public static final double DEFAULT_ENERGY = 1.0;
    public static final FieldDirection DEFAULT_DIRECTION =
            new FieldDirection(new Vec3(0.0, 0.0, 1.0), 0.0F);

    /** Constructor used by Minecraft's entity type loader. */
    public ManaFieldEntity(EntityType<ManaFieldEntity> type, Level level) {
        this(type, level, new RectangularFieldShape(), DEFAULT_DIRECTION, DEFAULT_ENERGY);
    }

    public ManaFieldEntity(EntityType<ManaFieldEntity> type, Level level,
                           MagicFieldShape shape, FieldDirection direction,
                           double energy) {
        super(type, level, shape, direction, ElementType.MANA, energy);
        syncShapeData();
    }

    /** Creates and positions a mana retention field emitted by {@code ManaFieldOp}. */
    public ManaFieldEntity(Level level, Vec3 position, MagicFieldShape shape,
                           FieldDirection direction, double energy) {
        this(ModEntities.MANA_FIELD.get(), level, shape, direction, energy);
        setPos(position);
    }

    @Override
    protected boolean discardsMatchingProjectiles() {
        return false;
    }

    @Override
    public List<BlockPos> equilibriumPositions() {
        return List.of();
    }

    @Override
    public OptionalLong equilibriumAt(BlockPos pos, ElementType element) {
        return OptionalLong.empty();
    }

    /**
     * Computes the mana decay-exemption ceiling from the field's average mana density:
     * {@code 100000 * (1 - exp(-average_mana))}.
     */
    public static long exemptionCapForAverageMana(double averageMana) {
        return com.astune.gyromancy.compile.operator.ManaFieldOp.exemptionCapForAverageMana(averageMana);
    }

    /** Current live mana decay-exemption ceiling inside this field (uses MANA slot only). */
    public long manaDecayExemptionCap() {
        return exemptionCapForAverageMana(averageEnergy(ElementType.MANA));
    }

    @Override
    public long decayExemptionAt(BlockPos pos, ElementType element) {
        if (element != ElementType.MANA) return 0L;
        long cap = manaDecayExemptionCap();
        if (cap <= 0L) return 0L;
        AABB bounds = fieldBounds();
        double cx = pos.getX() + 0.5;
        double cy = pos.getY() + 0.5;
        double cz = pos.getZ() + 0.5;
        if (cx < bounds.minX || cx > bounds.maxX
                || cy < bounds.minY || cy > bounds.maxY
                || cz < bounds.minZ || cz > bounds.maxZ) {
            return 0L;
        }
        return isInside(new Vec3(cx, cy, cz)) ? cap : 0L;
    }

    @Override
    protected void addShapeData(CompoundTag tag) {
        if (shape() instanceof RectangularFieldShape rectangle) {
            tag.putString(SHAPE_TYPE, RECTANGULAR_SHAPE);
            tag.putFloat(SHAPE_LENGTH, rectangle.length());
            tag.putFloat(SHAPE_WIDTH, rectangle.width());
            tag.putFloat(SHAPE_HEIGHT, rectangle.height());
        } else if (shape() instanceof CircularFieldShape circle) {
            tag.putString(SHAPE_TYPE, CIRCULAR_SHAPE);
            tag.putFloat(SHAPE_LENGTH, circle.length());
            tag.putFloat(SHAPE_WIDTH, circle.width());
            tag.putFloat(SHAPE_HEIGHT, circle.height());
        }
    }

    @Override
    protected MagicFieldShape readShape(CompoundTag tag) {
        String type = tag.getString(SHAPE_TYPE);
        if (!RECTANGULAR_SHAPE.equals(type) && !CIRCULAR_SHAPE.equals(type)) return shape();
        try {
            float length = tag.getFloat(SHAPE_LENGTH);
            float width = tag.getFloat(SHAPE_WIDTH);
            float height = tag.getFloat(SHAPE_HEIGHT);
            return RECTANGULAR_SHAPE.equals(type)
                    ? new RectangularFieldShape(length, width, height)
                    : new CircularFieldShape(length, width, height);
        } catch (IllegalArgumentException ignored) {
            return shape();
        }
    }
}
