package com.astune.gyromancy.compile.operator;

import com.astune.gyromancy.api.symbol.PositionedGlyph;
import com.astune.gyromancy.array.compile.OpInput;
import com.astune.gyromancy.array.runtime.OpRuntimeContext;
import net.minecraft.resources.ResourceLocation;
import net.minecraft.world.phys.Vec3;

import java.util.List;
import java.util.Objects;

public abstract class EmitOp implements CompiledOp {
    private final ResourceLocation id;
    private final PositionedGlyph boundary;
    private final List<OpInput> matchedInputs;
    private final List<OpInput> inputs;

    protected EmitOp(ResourceLocation id, PositionedGlyph boundary, List<OpInput> matchedInputs, List<OpInput> inputs) {
        this.id = id;
        this.boundary = boundary;
        this.matchedInputs = List.copyOf(matchedInputs);
        this.inputs = List.copyOf(inputs);
    }

    @Override
    public ResourceLocation id() {
        return id;
    }

    @Override
    public PositionedGlyph boundary() {
        return boundary;
    }

    @Override
    public List<OpInput> inputs() {
        return inputs;
    }

    public List<OpInput> matchedInputs() {
        return matchedInputs;
    }

    /** Transforms the effect instances prepared by the owning persistent operator. */
    public abstract List<Emission> transformEmissions(
            List<Emission> emissions, OpRuntimeContext context);

    /** A complete spawn plan; position is the final world-space effect position. */
    public record Emission(Vec3 position, Vec3 velocity, double motionSum,
                           float sizeScale, boolean hasMotion, List<EntityPayload> payloads) {
        public Emission {
            position = Objects.requireNonNull(position, "position");
            velocity = Objects.requireNonNull(velocity, "velocity");
            payloads = payloads == null ? List.of() : List.copyOf(payloads);
        }

        public Emission(Vec3 position, Vec3 velocity, double motionSum,
                        float sizeScale, boolean hasMotion) {
            this(position, velocity, motionSum, sizeScale, hasMotion, List.of());
        }

        public Emission withPosition(Vec3 position) {
            return new Emission(position, velocity, motionSum, sizeScale, hasMotion, payloads);
        }

        public Emission withVelocity(Vec3 velocity, double motionSum, boolean hasMotion) {
            return new Emission(position, velocity, motionSum, sizeScale, hasMotion, payloads);
        }

        public Emission withPayload(EntityPayload payload) {
            if (payload == null) return this;
            List<EntityPayload> combined = new java.util.ArrayList<>(payloads.size() + 1);
            combined.addAll(payloads);
            combined.add(payload);
            return new Emission(position, velocity, motionSum, sizeScale, hasMotion,
                    combined);
        }

        public Emission withPayloads(List<? extends EntityPayload> extra) {
            if (extra == null || extra.isEmpty()) return this;
            List<EntityPayload> combined = new java.util.ArrayList<>(
                    payloads.size() + extra.size());
            combined.addAll(payloads);
            combined.addAll(extra);
            return new Emission(position, velocity, motionSum, sizeScale, hasMotion,
                    combined);
        }
    }
}
