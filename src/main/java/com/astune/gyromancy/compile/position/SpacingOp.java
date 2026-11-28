package com.astune.gyromancy.compile.position;

import com.astune.gyromancy.Gyromancy;
import com.astune.gyromancy.api.element.ElementType;
import com.astune.gyromancy.api.element.ManaElements;
import com.astune.gyromancy.api.field.CircularFieldShape;
import com.astune.gyromancy.api.field.MagicFieldShape;
import com.astune.gyromancy.api.field.ShapeOrientation;
import com.astune.gyromancy.api.geometry.SurfaceFrame;
import com.astune.gyromancy.api.symbol.PositionedGlyph;
import com.astune.gyromancy.array.compile.OpInput;
import com.astune.gyromancy.compile.operator.CompiledOp;
import com.astune.gyromancy.compile.operator.ShapeOp;
import com.astune.gyromancy.compile.vector.VectorOp;
import com.astune.gyromancy.particle.ElementParticleOptions;
import com.astune.gyromancy.symbol.SymbolCatalog;
import com.mojang.serialization.Codec;
import com.mojang.serialization.codecs.RecordCodecBuilder;
import net.minecraft.core.BlockPos;
import net.minecraft.resources.ResourceLocation;
import net.minecraft.server.level.ServerLevel;
import net.minecraft.util.Mth;
import net.minecraft.util.RandomSource;
import net.minecraft.world.phys.AABB;
import net.minecraft.world.phys.Vec3;

import java.util.ArrayList;
import java.util.List;
import java.util.Optional;

/** Samples positions inside a shape, optionally translated by a nested vector. */
public final class SpacingOp extends PositionOp {
    public static final ResourceLocation ID =
            ResourceLocation.fromNamespaceAndPath(Gyromancy.MODID, "spacing");

    private static final int ACTIVATION_PARTICLES_PER_BLOCK = 3;
    private static final int MAX_ACTIVATION_PARTICLES = 150;
    private static final float ACTIVATION_PARTICLE_SIZE = 1.0F / 64.0F;
    private static final int ACTIVATION_PARTICLE_COLOR = 0xFFFFFFFF;


    private final List<OpInput> matchedInputs;
    private final ShapeOp shapeOp;
    private final VectorOp vectorOp;
    private final int shapeIndex;
    private final int vectorIndex;
    private final long quantity;
    private final boolean reverted;
    private final boolean uniform;
    private final PositionValue fixedValue;
    private boolean provided;
    private long lastActivationParticleTick = Long.MIN_VALUE;

    private SpacingOp(PositionedGlyph boundary, List<OpInput> matchedInputs,
                      List<OpInput> inputs, ShapeOp shapeOp, VectorOp vectorOp,
                      int shapeIndex, int vectorIndex,
                      long quantity, boolean reverted, boolean uniform, PositionValue fixedValue) {
        super(ID, boundary, inputs,
                SymbolCatalog.glyphColorFor(ResourceLocation.fromNamespaceAndPath(
                        Gyromancy.MODID, "fix")));
        this.matchedInputs = List.copyOf(matchedInputs);
        this.shapeOp = shapeOp;
        this.vectorOp = vectorOp;
        this.shapeIndex = shapeIndex;
        this.vectorIndex = vectorIndex;
        this.quantity = quantity;
        this.reverted = reverted;
        this.uniform = uniform;
        this.fixedValue = fixedValue;
    }

    public static final Codec<SpacingOp> CODEC = RecordCodecBuilder.create(instance -> instance.group(
            PositionOpSerialization.VEC3_CODEC.fieldOf("position")
                    .forGetter(op -> op.fixedValue.position()),
            PositionOpSerialization.VEC3_CODEC.fieldOf("direction")
                    .forGetter(op -> op.fixedValue.direction())
    ).apply(instance, (position, direction) -> fixed(
            new PositionValue(position, direction))));

    public static SpacingOp fixed(PositionValue value) {
        return new SpacingOp(null, List.of(), List.of(), null, null, -1, -1,
                1L, false, false, value);
    }

    static SpacingOp fromFactory(PositionedGlyph boundary, List<OpInput> matchedInputs,
                                 List<OpInput> inputs, SpacingFactoryBinding binding) {
        int shapeIndex = indexOfOperator(inputs, binding.shape());
        int vectorIndex = indexOfOperator(inputs, binding.vector());
        return new SpacingOp(boundary, matchedInputs, inputs,
                binding.shape(), binding.vector(), shapeIndex, vectorIndex,
                binding.quantity(), binding.reverted(), binding.uniform(), null);
    }

    private static int indexOfOperator(List<OpInput> inputs, CompiledOp operator) {
        if (operator == null) return -1;
        for (int index = 0; index < inputs.size(); index++) {
            if (inputs.get(index) instanceof OpInput.Op op
                    && op.operator() == operator) {
                return index;
            }
        }
        return -1;
    }

    @Override
    public List<PositionOp> instantiate(PositionContext activationContext) {
        if (fixedValue != null) return List.of(this);
        spawnActivationParticles(activationContext);
        List<PositionValue> sampled = sampleWorldPositions(activationContext);
        List<PositionOp> instances = new ArrayList<>(sampled.size());
        for (PositionValue value : sampled) {
            instances.add(new SpacingOp(boundary(), matchedInputs, List.of(),
                    null, null, -1, -1, 1L, reverted, uniform, value));
        }
        return List.copyOf(instances);
    }

    @Override
    protected Optional<PositionValue> providePosition(PositionContext context) {
        if (fixedValue == null || provided) return Optional.empty();
        provided = true;
        return Optional.of(fixedValue);
    }

    @Override
    public Optional<Vec3> initialPosition(PositionContext context) {
        return fixedValue == null ? Optional.empty() : Optional.of(fixedValue.position());
    }

    @Override
    public boolean containsPoint(Vec3 point, PositionContext context, Vec3 extraOffset) {
        if (point == null || fixedValue != null) return false;
        ShapeSample sample = shapeSample(context);
        Vec3 shift = extraOffset == null ? Vec3.ZERO : finiteOrZero(extraOffset);
        Vec3 center = sample.center().add(shift);
        return sample.shape().isInside(point.subtract(center), sample.orientation());
    }

    /** Samples one activation's world-space slots; only instantiation uses this. */
    private List<PositionValue> sampleWorldPositions(PositionContext context) {
        ShapeSample sample = shapeSample(context);
        AABB localBounds = sample.shape().bounds(ShapeOrientation.IDENTITY);
        if (uniform) {
            return sampleUniformGridPositions(sample, (int) quantity);
        }
        List<PositionValue> result = new ArrayList<>((int) quantity);
        RandomSource random = (context == null ? PositionContext.EMPTY : context).random();

        for (int index = 0; index < (int) quantity; index++) {
            Vec3 position;
            Vec3 fieldOffset;
            do {
                Vec3 local = new Vec3(
                        randomBetween(random, localBounds.minX, localBounds.maxX),
                        randomBetween(random, localBounds.minY, localBounds.maxY),
                        randomBetween(random, localBounds.minZ, localBounds.maxZ));
                fieldOffset = sample.orientation().toFieldSpace(local);
            } while (!sample.shape().isInside(fieldOffset, sample.orientation()));

            position = sample.center().add(fieldOffset);
            Vec3 direction = sample.arrayFacing();
            if (reverted) direction = direction.scale(-1.0);
            result.add(new PositionValue(position, direction));
        }
        return List.copyOf(result);
    }

    /** Arranges {@code targetCount} points on an isotropic 3D lattice inside the shape. */
    private List<PositionValue> sampleUniformGridPositions(ShapeSample sample, int targetCount) {
        if (targetCount <= 0) return List.of();
        Vec3 direction = sample.arrayFacing();
        if (reverted) direction = direction.scale(-1.0);

        AABB localBounds = sample.shape().bounds(ShapeOrientation.IDENTITY);
        Vec3 localCenter = localBounds.getCenter();
        if (targetCount == 1) {
            Vec3 pos = sample.center().add(sample.orientation().toFieldSpace(localCenter));
            return List.of(new PositionValue(pos, direction));
        }

        double sx = Math.max(1.0E-4, localBounds.getXsize());
        double sy = Math.max(1.0E-4, localBounds.getYsize());
        double sz = Math.max(1.0E-4, localBounds.getZsize());
        double maxDim = Math.max(sx, Math.max(sy, sz));

        double hi = maxDim;
        double lo = maxDim / Math.max(2.0, Math.cbrt(targetCount) * 2.0);
        List<Vec3> bestOffsets = collectLatticeOffsets(sample, localCenter, sx, sy, sz, lo);
        while (bestOffsets.size() < targetCount && lo > maxDim * 1.0E-4) {
            lo *= 0.5;
            bestOffsets = collectLatticeOffsets(sample, localCenter, sx, sy, sz, lo);
        }

        for (int iter = 0; iter < 14; iter++) {
            double mid = 0.5 * (lo + hi);
            List<Vec3> candidate = collectLatticeOffsets(sample, localCenter, sx, sy, sz, mid);
            if (candidate.size() >= targetCount) {
                bestOffsets = candidate;
                lo = mid;
            } else {
                hi = mid;
            }
        }

        List<PositionValue> result = new ArrayList<>(targetCount);
        if (bestOffsets.isEmpty()) {
            Vec3 fallback = sample.center().add(sample.orientation().toFieldSpace(localCenter));
            for (int i = 0; i < targetCount; i++) {
                result.add(new PositionValue(fallback, direction));
            }
            return List.copyOf(result);
        }

        int total = bestOffsets.size();
        for (int i = 0; i < targetCount; i++) {
            int idx = total >= targetCount
                    ? (int) (((long) i * total) / targetCount)
                    : (i % total);
            result.add(new PositionValue(sample.center().add(bestOffsets.get(idx)), direction));
        }
        return List.copyOf(result);
    }

    private static List<Vec3> collectLatticeOffsets(ShapeSample sample, Vec3 localCenter,
                                                    double sx, double sy, double sz, double step) {
        int nx = Math.max(1, (int) Math.floor(sx / step));
        int ny = Math.max(1, (int) Math.floor(sy / step));
        int nz = Math.max(1, (int) Math.floor(sz / step));
        double ox = localCenter.x - 0.5 * (nx - 1) * step;
        double oy = localCenter.y - 0.5 * (ny - 1) * step;
        double oz = localCenter.z - 0.5 * (nz - 1) * step;

        List<Vec3> offsets = new ArrayList<>();
        for (int ix = 0; ix < nx; ix++) {
            double lx = ox + ix * step;
            for (int iy = 0; iy < ny; iy++) {
                double ly = oy + iy * step;
                for (int iz = 0; iz < nz; iz++) {
                    Vec3 fieldOffset = sample.orientation().toFieldSpace(
                            new Vec3(lx, ly, oz + iz * step));
                    if (sample.shape().isInside(fieldOffset, sample.orientation())) {
                        offsets.add(fieldOffset);
                    }
                }
            }
        }
        return offsets;
    }

    /** Shape, orientation and centre shared by sampling and the activation burst. */
    private ShapeSample shapeSample(PositionContext context) {
        PositionContext effective = context == null ? PositionContext.EMPTY : context;
        Vec3 arrayOrigin = effective.arrayOrigin();
        Vec3 arrayFacing = unit(reference(effective).frame().normal());
        if (arrayFacing.lengthSqr() < 1.0E-8) arrayFacing = directionFallback();

        Vec3 displacement = vectorOp == null ? Vec3.ZERO
                : finiteOrZero(vectorOp.provide(effective.vectorContext()));
        Vec3 shapeForward = displacement.lengthSqr() >= 1.0E-8
                ? displacement.normalize().scale(-1.0) : arrayFacing;
        ShapeOrientation orientation = new ShapeOrientation(shapeForward, 0.0F);
        MagicFieldShape shape = shapeOp == null ? defaultShape(effective)
                : shapeOp.materializedShape().orElseGet(() -> defaultShape(effective));
        return new ShapeSample(shape, orientation, arrayOrigin.add(displacement), arrayFacing);
    }

    /** One burst per activation, randomly distributed through the sampled shape's air blocks. */
    private void spawnActivationParticles(PositionContext context) {
        if (context == null || !(context.level() instanceof ServerLevel level)) return;
        if (context.tick() == lastActivationParticleTick) return;
        lastActivationParticleTick = context.tick();

        ShapeSample sample = shapeSample(context);
        AABB bounds = sample.shape().bounds(sample.orientation()).move(sample.center());
        List<BlockPos> blocks = BlockPos.betweenClosedStream(bounds)
                .filter(level::hasChunkAt)
                .filter(level::isEmptyBlock)
                .filter(pos -> sample.shape().isInside(
                        pos.getCenter().subtract(sample.center()), sample.orientation()))
                .map(BlockPos::immutable)
                .toList();
        if (blocks.isEmpty()) return;

        int particleCount = Mth.clamp(blocks.size() * ACTIVATION_PARTICLES_PER_BLOCK,
                3, MAX_ACTIVATION_PARTICLES);
        RandomSource random = context.random();
        for (int index = 0; index < particleCount; index++) {
            BlockPos block = blocks.get(random.nextInt(blocks.size()));
            Vec3 position = new Vec3(
                    block.getX() + random.nextDouble(),
                    block.getY() + random.nextDouble(),
                    block.getZ() + random.nextDouble());
            level.sendParticles(new ElementParticleOptions(
                            ACTIVATION_PARTICLE_COLOR, ACTIVATION_PARTICLE_SIZE),
                    position.x, position.y, position.z, 1, 0.0, 0.0, 0.0, 0.0);
        }
    }

    private record ShapeSample(MagicFieldShape shape, ShapeOrientation orientation,
                               Vec3 center, Vec3 arrayFacing) {}

    private static PositionContext.Reference reference(PositionContext context) {
        return context.live().or(() -> context.activation()).or(() -> context.compile())
                .orElseGet(() -> new PositionContext.Reference(
                        SurfaceFrame.facing(
                                Vec3.ZERO, new Vec3(0.0, 0.0, 1.0), new Vec3(0.0, 1.0, 0.0)),
                        Vec3.ZERO));
    }

    private MagicFieldShape defaultShape(PositionContext context) {
        double size = context.arraySize();
        if (!Double.isFinite(size) || size <= 0.0) {
            size = boundary() == null ? CircularFieldShape.DEFAULT_SIZE
                    : Math.max(boundary().length(), boundary().width());
        }
        size = Math.min(CircularFieldShape.MAX_SIZE,
                Math.max(0.01, size));
        float diameter = (float) size;
        return new CircularFieldShape(diameter, diameter, diameter);
    }

    private static Vec3 unit(Vec3 vector) {
        return vector == null || !Double.isFinite(vector.x) || !Double.isFinite(vector.y)
                || !Double.isFinite(vector.z) || vector.lengthSqr() < 1.0E-8
                ? Vec3.ZERO : vector.normalize();
    }

    private static Vec3 finiteOrZero(Vec3 vector) {
        return vector == null || !Double.isFinite(vector.x) || !Double.isFinite(vector.y)
                || !Double.isFinite(vector.z) ? Vec3.ZERO : vector;
    }

    private static Vec3 directionFallback() {
        return new Vec3(0.0, 0.0, 1.0);
    }

    private static double randomBetween(RandomSource random, double minimum, double maximum) {
        return minimum + random.nextDouble() * (maximum - minimum);
    }

    @Override
    public ManaElements getCost() {
        double[] cost = DEFAULT_COST.values();
        cost[ElementType.MANA.ordinal()] += quantity * 10.0;
        return new ManaElements(cost);
    }

    @Override
    public SpacingOp copyWithInputs(List<OpInput> inputs) {
        ShapeOp shape = shapeOp;
        if (shapeIndex >= 0) {
            if (shapeIndex >= inputs.size()
                    || !(inputs.get(shapeIndex) instanceof OpInput.Op op)
                    || !(op.operator() instanceof ShapeOp replacement)) {
                throw new IllegalStateException("Spacing shape binding moved");
            }
            shape = replacement;
        }
        VectorOp vector = vectorOp;
        if (vectorIndex >= 0) {
            if (vectorIndex >= inputs.size()
                    || !(inputs.get(vectorIndex) instanceof OpInput.Op op)
                    || !(op.operator() instanceof VectorOp replacement)) {
                throw new IllegalStateException("Spacing vector binding moved");
            }
            vector = replacement;
        }
        return new SpacingOp(boundary(), matchedInputs, inputs, shape, vector,
                shapeIndex, vectorIndex, quantity, reverted, uniform, fixedValue);
    }
}
