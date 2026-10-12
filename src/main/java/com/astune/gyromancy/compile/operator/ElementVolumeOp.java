package com.astune.gyromancy.compile.operator;

import com.astune.gyromancy.Gyromancy;
import com.astune.gyromancy.api.element.ElementType;
import com.astune.gyromancy.util.MagicBallGeometry;
import com.mojang.serialization.Codec;
import com.mojang.serialization.codecs.RecordCodecBuilder;
import net.minecraft.core.BlockPos;
import net.minecraft.resources.ResourceLocation;

import java.util.List;
import java.util.Locale;

/**
 * Controls a magic ball's target volume from its surrounding element concentration and available mana.
 */
public final class ElementVolumeOp extends OnEntityTickOp {
    /** Radius in blocks; projectile geometry stores size as a diameter. */
    public static final double DEFAULT_MAXIMUM_SIZE = 2.5;
    public static final ResourceLocation ID =
            ResourceLocation.fromNamespaceAndPath(Gyromancy.MODID, "element_volume");
    private static final Codec<ElementType> ELEMENT_CODEC = Codec.STRING.xmap(
            name -> ElementType.valueOf(name.toUpperCase(Locale.ROOT)),
            element -> element.name().toLowerCase(Locale.ROOT));
    public static final Codec<ElementVolumeOp> CODEC = RecordCodecBuilder.create(instance -> instance.group(
            ELEMENT_CODEC.fieldOf("element").forGetter(op -> op.element),
            Codec.STRING.optionalFieldOf("stored_mana_key", "").forGetter(op -> op.storedManaKey),
            Codec.INT.fieldOf("interval").forGetter(op -> op.interval),
            Codec.DOUBLE.fieldOf("volume_loss").forGetter(op -> op.volumeLoss),
            Codec.DOUBLE.fieldOf("equilibrium").forGetter(op -> op.equilibrium),
            Codec.DOUBLE.fieldOf("max_volume_element_level").forGetter(op -> op.maxVolumeElementLevel),
            Codec.DOUBLE.fieldOf("mana_to_volume").forGetter(op -> op.manaToVolume),
            Codec.DOUBLE.optionalFieldOf("maximum_size", DEFAULT_MAXIMUM_SIZE).forGetter(op -> op.maximumSize)
    ).apply(instance, ElementVolumeOp::new));

    private static final double DEFAULT_VOLUME_LOSS_PER_TICK = 0.01;
    private static final double DEFAULT_EQUILIBRIUM = 100.0;
    private final ElementType element;
    private final String storedManaKey;
    private final int interval;
    private final double volumeLoss;
    private final double equilibrium;
    private final double maxVolumeElementLevel;
    private final double manaToVolume;
    private final double maximumSize;

    public ElementVolumeOp(ElementType element, String storedManaKey, int interval,
                           double volumeLoss, double equilibrium, double maxVolumeElementLevel,
                           double manaToVolume) {
        this(element, storedManaKey, interval, volumeLoss, equilibrium, maxVolumeElementLevel,
                manaToVolume, DEFAULT_MAXIMUM_SIZE);
    }

    public ElementVolumeOp(ElementType element, String storedManaKey, int interval,
                           double volumeLoss, double equilibrium, double maxVolumeElementLevel,
                           double manaToVolume, double maximumSize) {
        this.element = element;
        this.storedManaKey = storedManaKey;
        this.interval = interval;
        this.volumeLoss = volumeLoss;
        this.equilibrium = equilibrium;
        this.maxVolumeElementLevel = maxVolumeElementLevel;
        this.manaToVolume = manaToVolume;
        if (!Double.isFinite(maximumSize) || maximumSize <= 0.0) {
            throw new IllegalArgumentException("Maximum projectile size radius must be finite and positive");
        }
        this.maximumSize = maximumSize;
    }

    public static ElementVolumeOp stability(ElementType element) {
        return new ElementVolumeOp(element, "", 1,
                DEFAULT_VOLUME_LOSS_PER_TICK, DEFAULT_EQUILIBRIUM,
                0.0, 0.0);
    }

    @Override
    public ResourceLocation typeId() {
        return ID;
    }

    @Override
    protected Codec<ElementVolumeOp> codec() {
        return CODEC;
    }

    ElementType element() { return element; }
    String storedManaKey() { return storedManaKey; }
    int interval() { return interval; }

    @Override
    public TickPhase tickPhase() {
        return TickPhase.GROW;
    }

    @Override
    public void onEntityTick(EntityTickContext ctx) {
        if (ctx.isClientSide() || !ctx.isFullyGrown() || interval <= 0 || ctx.tickCount() % interval != 0) return;

        List<BlockPos> positions = MagicBallGeometry.containedPositions(ctx.position(), ctx.targetSize());
        if (positions.isEmpty()) return;

        double volume = MagicBallGeometry.volume(ctx.targetSize());
        double average = (double) ctx.elementStorage().sum(
                ctx.level(), positions, element) / positions.size();

        double maximumVolume = maximumVolume();
        boolean wasAtMaximumSize = volume >= maximumVolume;
        double lostVolume = lostVolume(volume, average);
        volume -= lostVolume;
        ctx.setAverageElementLevel(average);

        if (wasAtMaximumSize) {
            if (lostVolume > 0.0) ctx.setTargetVolume(volume);
            return;
        }

        if (manaToVolume <= 0.0 || storedManaKey.isEmpty()) {
            if (lostVolume > 0.0) ctx.setTargetVolume(volume);
            return;
        }

        long storedMana = storedManaKey.isEmpty() ? 0L : ctx.longValue(storedManaKey);
        long manaBudget = manaBudget(volume, average);
        storedMana = Math.min(storedMana, manaBudget);
        storedMana += drainMana(ctx, positions, Math.max(0L, manaBudget - storedMana));

        long manaToGrow = Math.min(storedMana, manaBudget);
        if (!storedManaKey.isEmpty()) ctx.put(storedManaKey, storedMana - manaToGrow);
        if (lostVolume > 0.0 || manaToGrow > 0L) {
            ctx.setTargetVolume(Math.min(maximumVolume, grownVolume(volume, manaToGrow)));
        }
    }

    double lostVolume(double volume, double averageElementLevel) {
        double equilibriumAverage = Math.max(0.0, equilibrium * volume);
        if (averageElementLevel >= equilibriumAverage) return 0.0;
        double logarithmicAverage = equilibriumAverage <= 0.0
                ? 0.0
                : Math.log1p(Math.max(0.0, averageElementLevel)) / Math.log1p(equilibriumAverage);
        double lossPenalty = Math.clamp(1.0 - logarithmicAverage, 0.0, 1.0);
        double baseLoss = Math.max(0.0, Math.min(
                volume * 0.005 + volumeLoss * interval,
                volume - MagicBallGeometry.volume(0.1F)));
        return baseLoss * lossPenalty;
    }

    long manaBudget(double volume, double averageElementLevel) {
        long budget = (long)Math.ceil((volume * 0.05 + volumeLoss * interval) / manaToVolume);
        double allowedVolumeGain = Math.max(0.0, maximumVolume() - volume);
        if (maxVolumeElementLevel > 0.0) {
            double maxVolumeByElement = averageElementLevel / maxVolumeElementLevel;
            allowedVolumeGain = Math.min(allowedVolumeGain,
                    Math.max(0.0, maxVolumeByElement - volume));
        }
        budget = Math.min(budget, (long)Math.floor(allowedVolumeGain / manaToVolume));
        return Math.max(0L, budget);
    }

    double grownVolume(double volume, long manaToGrow) {
        return volume + manaToGrow * manaToVolume;
    }

    private double maximumVolume() {
        return MagicBallGeometry.volume((float) (maximumSize * 2.0));
    }

    private static long drainMana(EntityTickContext ctx, List<BlockPos> positions, long needed) {
        return ctx.elementStorage().consume(
                ctx.level(), positions, ElementType.MANA, needed);
    }
}
