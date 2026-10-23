package com.astune.gyromancy.entity;

import com.astune.gyromancy.api.effect.MagicEffect;
import com.astune.gyromancy.compile.operator.EntityPayload;
import com.astune.gyromancy.compile.operator.EntityTickContext;
import com.astune.gyromancy.compile.operator.PayloadRunner;
import net.minecraft.nbt.CompoundTag;
import net.minecraft.server.level.ServerLevel;
import net.minecraft.world.level.Level;

import java.util.ArrayList;
import java.util.Collection;
import java.util.List;
import java.util.UUID;

/**
 * Shared payload list lifecycle for entity-backed effect hosts.
 *
 * <p>Hosts differ in how they synchronize and persist the list, but the
 * ordering, initialization, per-tick execution, array binding and removal
 * semantics are identical. Keeping them here prevents the projection host and
 * {@link MagicEntity} from owning two divergent copies of the same rules.</p>
 */
public final class EntityPayloadHost {
    private List<EntityPayload> payload = new ArrayList<>();
    private boolean initialized;

    public List<EntityPayload> payload() {
        return List.copyOf(payload);
    }

    public boolean isEmpty() {
        return payload.isEmpty();
    }

    public void setPayload(Collection<? extends EntityPayload> payload) {
        this.payload = new ArrayList<>(EntityPayload.orderedByTickPhase(payload));
        this.initialized = true;
    }

    /** Initializes from defaults once; returns {@code true} when it changed. */
    public boolean initialize(Collection<? extends EntityPayload> defaults) {
        if (initialized) return false;
        setPayload(defaults);
        return true;
    }

    /** Runs the payload phase once for the supplied host. */
    public void tick(MagicEffect owner, java.util.Map<String, Object> data) {
        if (payload.isEmpty()) return;
        PayloadRunner.run(payload, EntityTickContext.of(owner, data));
    }

    /** Rebinds every payload to the owning array. */
    public void bindToArray(Level level, UUID arrayId) {
        if (level instanceof ServerLevel serverLevel) {
            payload.forEach(op -> op.bindToArray(serverLevel, arrayId));
        } else {
            payload.forEach(op -> op.bindToArray(arrayId));
        }
    }

    /** Notifies every payload that its host is leaving the level. */
    public void onOwnerRemoved(Level level, MagicEffect owner) {
        payload.forEach(op -> op.onOwnerRemoved(level, owner));
    }

    public void save(CompoundTag tag, String key) {
        tag.put(key, EntityPayload.savePayloadList(payload));
    }

    public void load(CompoundTag tag, String key,
                     Collection<? extends EntityPayload> fallback) {
        setPayload(EntityPayload.loadPayloadList(tag, key, List.copyOf(fallback)));
    }
}
