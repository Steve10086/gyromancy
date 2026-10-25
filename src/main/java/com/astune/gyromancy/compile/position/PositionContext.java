package com.astune.gyromancy.compile.position;

import com.astune.gyromancy.api.geometry.SurfaceFrame;
import com.astune.gyromancy.compile.vector.VectorContext;
import net.minecraft.util.RandomSource;
import net.minecraft.world.level.Level;
import net.minecraft.world.phys.Vec3;
import org.jetbrains.annotations.Nullable;

import java.util.Optional;

/** Runtime frame references available to PositionOps. */
public record PositionContext(
        Optional<Reference> compile,
        Optional<Reference> activation,
        Optional<Reference> live,
        long tick,
        double arraySize,
        Vec3 arrayOrigin,
        Vec3 velocity,
        Vec3 facing,
        double gravity,
        RandomSource random,
        Vec3 ownerPosition,
        @Nullable Level level
) {
    public static final PositionContext EMPTY = new PositionContext(
            Optional.empty(), Optional.empty(), Optional.empty(), 0L,
            0.0, Vec3.ZERO, Vec3.ZERO, Vec3.ZERO, 0.0, RandomSource.create(),
            Vec3.ZERO, null);

    public PositionContext {
        compile = compile == null ? Optional.empty() : compile;
        activation = activation == null ? Optional.empty() : activation;
        live = live == null ? Optional.empty() : live;
        arraySize = Double.isFinite(arraySize) && arraySize > 0.0 ? arraySize : 0.0;
        if (!isFinite(arrayOrigin)) {
            if (live.isPresent()) arrayOrigin = live.get().origin();
            else if (activation.isPresent()) arrayOrigin = activation.get().origin();
            else if (compile.isPresent()) arrayOrigin = compile.get().origin();
            else arrayOrigin = Vec3.ZERO;
        }
        velocity = velocity == null ? Vec3.ZERO : velocity;
        facing = facing == null ? Vec3.ZERO : facing;
        gravity = Double.isFinite(gravity) ? gravity : 0.0;
        random = random == null ? RandomSource.create() : random;
        if (!isFinite(ownerPosition)) {
            if (live.isPresent()) ownerPosition = live.get().origin();
            else ownerPosition = arrayOrigin;
        }
    }

    public PositionContext(Reference compile, Reference activation, Reference live, long tick) {
        this(Optional.ofNullable(compile), Optional.ofNullable(activation),
                Optional.ofNullable(live), tick, 0.0, null, Vec3.ZERO, Vec3.ZERO,
                0.0, RandomSource.create(), null, null);
    }

    /** Retains the original optional-reference constructor for existing providers. */
    public PositionContext(Optional<Reference> compile, Optional<Reference> activation,
                           Optional<Reference> live, long tick) {
        this(compile, activation, live, tick, 0.0, null, Vec3.ZERO, Vec3.ZERO,
                0.0, RandomSource.create(), null, null);
    }

    public PositionContext(Reference compile, Reference activation, Reference live, long tick,
                           double arraySize, Vec3 velocity, Vec3 facing,
                           double gravity, RandomSource random) {
        this(Optional.ofNullable(compile), Optional.ofNullable(activation),
                Optional.ofNullable(live), tick, arraySize, null, velocity, facing, gravity, random,
                null, null);
    }

    public PositionContext(Reference compile, Reference activation, Reference live, long tick,
                           double arraySize, Vec3 arrayOrigin, Vec3 velocity, Vec3 facing,
                           double gravity, RandomSource random) {
        this(Optional.ofNullable(compile), Optional.ofNullable(activation),
                Optional.ofNullable(live), tick, arraySize, arrayOrigin,
                velocity, facing, gravity, random, null, null);
    }

    public PositionContext(Optional<Reference> compile, Optional<Reference> activation,
                           Optional<Reference> live, long tick, double arraySize,
                           Vec3 arrayOrigin, Vec3 velocity, Vec3 facing,
                           double gravity, RandomSource random) {
        this(compile, activation, live, tick, arraySize, arrayOrigin,
                velocity, facing, gravity, random, null, null);
    }

    public PositionContext(Reference compile, Reference activation, Reference live, long tick,
                           double arraySize, Vec3 arrayOrigin, Vec3 velocity, Vec3 facing,
                           double gravity, RandomSource random, Vec3 ownerPosition) {
        this(Optional.ofNullable(compile), Optional.ofNullable(activation),
                Optional.ofNullable(live), tick, arraySize, arrayOrigin,
                velocity, facing, gravity, random, ownerPosition, null);
    }

    public PositionContext(Reference compile, Reference activation, Reference live, long tick,
                           double arraySize, Vec3 arrayOrigin, Vec3 velocity, Vec3 facing,
                           double gravity, RandomSource random, Vec3 ownerPosition,
                           @Nullable Level level) {
        this(Optional.ofNullable(compile), Optional.ofNullable(activation),
                Optional.ofNullable(live), tick, arraySize, arrayOrigin,
                velocity, facing, gravity, random, ownerPosition, level);
    }

    /** Runtime inputs needed when a PositionOp delegates direction to a VectorOp. */
    public VectorContext vectorContext() {
        Vec3 arrayNormal = live.map(Reference::frame)
                .or(() -> activation.map(Reference::frame))
                .or(() -> compile.map(Reference::frame))
                .map(SurfaceFrame::normal)
                .orElse(Vec3.ZERO);
        return new VectorContext(
                compile.map(Reference::frame), activation.map(Reference::frame),
                live.map(Reference::frame), velocity, facing, arrayNormal, tick, gravity);
    }

    private static boolean isFinite(Vec3 vector) {
        return vector != null && Double.isFinite(vector.x)
                && Double.isFinite(vector.y) && Double.isFinite(vector.z);
    }

    /** Orientation and world origin for one reference frame. */
    public record Reference(SurfaceFrame frame, Vec3 origin) {
        public Reference {
            if (frame == null || origin == null) {
                throw new IllegalArgumentException("A position reference needs a frame and origin");
            }
        }
    }
}
