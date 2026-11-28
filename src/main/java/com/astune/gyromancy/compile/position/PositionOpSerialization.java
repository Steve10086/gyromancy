package com.astune.gyromancy.compile.position;

import com.mojang.serialization.Codec;
import com.mojang.serialization.Dynamic;
import com.mojang.serialization.codecs.RecordCodecBuilder;
import net.minecraft.nbt.NbtOps;
import net.minecraft.resources.ResourceLocation;
import net.minecraft.world.phys.Vec3;

import java.util.List;
import java.util.Objects;
import java.util.Optional;
import java.util.concurrent.CopyOnWriteArrayList;

/** Adapter-based persistence contract for concrete PositionOps. */
public final class PositionOpSerialization {
    public static final Codec<Vec3> VEC3_CODEC = RecordCodecBuilder.create(instance -> instance.group(
            Codec.DOUBLE.fieldOf("x").forGetter(vector -> vector.x),
            Codec.DOUBLE.fieldOf("y").forGetter(vector -> vector.y),
            Codec.DOUBLE.fieldOf("z").forGetter(vector -> vector.z)
    ).apply(instance, Vec3::new));

    public static final Codec<PositionValue> POSITION_VALUE_CODEC = RecordCodecBuilder.create(instance -> instance.group(
            VEC3_CODEC.fieldOf("position").forGetter(PositionValue::position),
            VEC3_CODEC.fieldOf("direction").forGetter(PositionValue::direction)
    ).apply(instance, PositionValue::new));

    public static final Codec<SerializedPosition> CODEC = RecordCodecBuilder.create(instance -> instance.group(
            ResourceLocation.CODEC.fieldOf("type").forGetter(SerializedPosition::type),
            Codec.PASSTHROUGH.fieldOf("data").forGetter(SerializedPosition::data)
    ).apply(instance, SerializedPosition::new));

    private static final List<Adapter<?>> ADAPTERS = new CopyOnWriteArrayList<>();

    static {
        register(new Adapter<SpacingOp>() {
            @Override
            public ResourceLocation id() {
                return SpacingOp.ID;
            }

            @Override
            public Class<SpacingOp> positionType() {
                return SpacingOp.class;
            }

            @Override
            public Codec<SpacingOp> codec() {
                return SpacingOp.CODEC;
            }
        });
        register(new Adapter<EngagingOp>() {
            @Override
            public ResourceLocation id() {
                return EngagingOp.ID;
            }

            @Override
            public Class<EngagingOp> positionType() {
                return EngagingOp.class;
            }

            @Override
            public Codec<EngagingOp> codec() {
                return EngagingOp.CODEC;
            }
        });
        register(new Adapter<PositionAddOp>() {
            @Override
            public ResourceLocation id() {
                return PositionAddOp.ID;
            }

            @Override
            public Class<PositionAddOp> positionType() {
                return PositionAddOp.class;
            }

            @Override
            public Codec<PositionAddOp> codec() {
                return PositionAddOp.CODEC;
            }
        });
        register(new Adapter<TowardOriginOp>() {
            @Override
            public ResourceLocation id() {
                return TowardOriginOp.ID;
            }

            @Override
            public Class<TowardOriginOp> positionType() {
                return TowardOriginOp.class;
            }

            @Override
            public Codec<TowardOriginOp> codec() {
                return TowardOriginOp.CODEC;
            }
        });
        register(new Adapter<DirectionOp>() {
            @Override
            public ResourceLocation id() {
                return DirectionOp.ID;
            }

            @Override
            public Class<DirectionOp> positionType() {
                return DirectionOp.class;
            }

            @Override
            public Codec<DirectionOp> codec() {
                return DirectionOp.CODEC;
            }
        });
        register(new Adapter<RandomDirectionOp>() {
            @Override
            public ResourceLocation id() {
                return RandomDirectionOp.ID;
            }

            @Override
            public Class<RandomDirectionOp> positionType() {
                return RandomDirectionOp.class;
            }

            @Override
            public Codec<RandomDirectionOp> codec() {
                return RandomDirectionOp.CODEC;
            }
        });
    }

    private PositionOpSerialization() {}

    public static void register(Adapter<?> adapter) {
        Objects.requireNonNull(adapter, "adapter");
        ADAPTERS.removeIf(existing -> existing.id().equals(adapter.id()));
        ADAPTERS.add(adapter);
    }

    public static Optional<SerializedPosition> encode(PositionOp position) {
        return ADAPTERS.stream()
                .filter(adapter -> adapter.positionType().isInstance(position))
                .findFirst()
                .flatMap(adapter -> encode(adapter, position));
    }

    public static PositionOp decode(SerializedPosition serialized) {
        Objects.requireNonNull(serialized, "serialized");
        Adapter<?> adapter = ADAPTERS.stream()
                .filter(candidate -> candidate.id().equals(serialized.type()))
                .findFirst()
                .orElseThrow(() -> new IllegalArgumentException(
                        "Unknown position op adapter: " + serialized.type()));
        return decode(adapter, serialized.data());
    }

    private static <T extends PositionOp> Optional<SerializedPosition> encode(
            Adapter<T> adapter, PositionOp position) {
        T typed = adapter.positionType().cast(position);
        return adapter.codec().encodeStart(NbtOps.INSTANCE, typed)
                .result()
                .map(data -> new SerializedPosition(adapter.id(),
                        new Dynamic<>(NbtOps.INSTANCE, data)));
    }

    private static <T extends PositionOp> PositionOp decode(Adapter<T> adapter,
                                                              Dynamic<?> data) {
        return data.decode(adapter.codec()).getOrThrow().getFirst();
    }

    public interface Adapter<T extends PositionOp> {
        ResourceLocation id();

        Class<T> positionType();

        Codec<T> codec();
    }

    public record SerializedPosition(ResourceLocation type, Dynamic<?> data) {
        public SerializedPosition {
            if (type == null || data == null) {
                throw new IllegalArgumentException("A serialized PositionOp needs type and data");
            }
        }
    }
}
