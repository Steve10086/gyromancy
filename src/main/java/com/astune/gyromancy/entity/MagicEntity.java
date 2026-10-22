package com.astune.gyromancy.entity;

import com.astune.gyromancy.api.array.ArrayObject;
import com.astune.gyromancy.api.effect.MagicEffect;
import com.astune.gyromancy.api.geometry.SurfaceFrame;
import com.astune.gyromancy.compile.operator.EntityPayload;
import com.astune.gyromancy.registry.ModAttachments;
import net.minecraft.core.BlockPos;
import net.minecraft.nbt.CompoundTag;
import net.minecraft.nbt.Tag;
import net.minecraft.network.syncher.EntityDataAccessor;
import net.minecraft.network.syncher.EntityDataSerializers;
import net.minecraft.network.syncher.SynchedEntityData;
import net.minecraft.world.damagesource.DamageSource;
import net.minecraft.world.entity.Entity;
import net.minecraft.world.entity.EntityType;
import net.minecraft.world.entity.MoverType;
import net.minecraft.world.level.Level;
import net.minecraft.world.level.material.PushReaction;
import net.minecraft.server.level.ServerLevel;
import net.minecraft.world.phys.AABB;
import net.minecraft.world.phys.Vec3;
import org.jetbrains.annotations.NotNull;

import java.util.ArrayList;
import java.util.HashMap;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Map;
import java.util.Optional;
import java.util.Set;
import java.util.UUID;

public abstract class MagicEntity extends Entity implements MagicEffect {
    private static final EntityDataAccessor<CompoundTag> DATA_PAYLOAD =
            SynchedEntityData.defineId(MagicEntity.class, EntityDataSerializers.COMPOUND_TAG);
    private static final EntityDataAccessor<CompoundTag> DATA_PAYLOAD_STATES =
            SynchedEntityData.defineId(MagicEntity.class, EntityDataSerializers.COMPOUND_TAG);
    private static final String PAYLOAD_KEY = "Payload";

    private final Map<String, Object> runtimeData = new HashMap<>();
    private final EntityPayloadHost payloadHost = new EntityPayloadHost();
    private Object parent;
    private boolean parentAssigned;
    private boolean parentBindingAllowed = true;
    /** Prevents re-triggering subclass discard timers every tick. */
    private boolean missingArrayParentDiscardRequested;
    private String savedParentType;
    private UUID savedParentArrayId;
    private UUID savedParentEntityId;
    protected UUID boundArrayId;
    protected Vec3 velocityThisTick = Vec3.ZERO;
    private double gravity;

    protected MagicEntity(EntityType<?> type, Level level) {
        super(type, level);
    }

    public final double gravity() {
        return gravity;
    }

    public final void setGravity(double gravity) {
        this.gravity = Double.isFinite(gravity) ? gravity : 0.0;
    }

    protected final void applyGravity() {
        if (gravity != 0.0) {
            setDeltaMovement(getDeltaMovement().add(0.0, -gravity, 0.0));
        }
    }
    public void readyToDiscard(){
        this.discard();
    }
    @Override
    public final void tick() {
        if (!level().isClientSide && !missingArrayParentDiscardRequested
                && hasMissingSavedArrayParent()) {
            missingArrayParentDiscardRequested = true;
            readyToDiscard();
            if (!isAlive()) return;
        }
        if (!tickBeforePayload() || !isAlive()) return;
        tickPayloads();
        if (!isAlive()) return;
        tickAfterPayload();
        velocityThisTick = getDeltaMovement();
    }

    protected boolean tickBeforePayload() {
        return true;
    }

    protected void tickAfterPayload() {
    }
    public Vec3 velocityThisTick() {
        return velocityThisTick;
    }
    public void setPayload(List<? extends EntityPayload> payload) {
        payloadHost.setPayload(payload);
        entityData.set(DATA_PAYLOAD, payloadTag(payloadHost.payload()));
    }

    /**
     * Applies payload and runtime state supplied by a non-entity effect host.
     * Entity-backed sources use {@link #transferFusionStateTo(MagicEffect)}
     * to additionally copy their ownership and motion state.
     */
    public final boolean acceptFusionPayloadState(List<? extends EntityPayload> sourcePayload,
                                                  Map<String, Object> sourceRuntimeData,
                                                  Vec3 sourcePosition) {
        Optional<List<EntityPayload>> copiedPayload = EntityPayload.copyPayloadList(sourcePayload, level());
        if (copiedPayload.isEmpty()) return false;

        setPayload(copiedPayload.get());
        copyRuntimeData(sourceRuntimeData, runtimeData);
        setPos(sourcePosition);
        return true;
    }

    @Override
    public boolean transferFusionStateTo(MagicEffect destination) {
        if (!(destination instanceof MagicEntity target)
                || target == this
                || target.level() != level()
                || !canTransferAdditionalFusionStateTo(target)) {
            return false;
        }

        initializeDefaultPayload();
        if (!target.acceptFusionPayloadState(payloadHost.payload(), runtimeData, position())) return false;

        target.parent = parent;
        target.parentAssigned = parentAssigned;
        target.parentBindingAllowed = parentBindingAllowed;
        target.savedParentType = savedParentType;
        target.savedParentArrayId = savedParentArrayId;
        target.savedParentEntityId = savedParentEntityId;
        target.setGravity(gravity);
        target.setDeltaMovement(getDeltaMovement());
        target.setYRot(getYRot());
        target.setXRot(getXRot());
        target.velocityThisTick = velocityThisTick;
        copyAdditionalFusionStateTo(target);

        UUID arrayId = payloadArrayIdForFusion();
        if (arrayId != null) target.bindPayloadToArray(arrayId);
        return true;
    }

    /** Allows subclasses with non-transferable state to reject incompatible targets. */
    protected boolean canTransferAdditionalFusionStateTo(MagicEntity target) {
        return true;
    }

    /** Copies subclass-owned activation state after common MagicEntity state has been copied. */
    protected void copyAdditionalFusionStateTo(MagicEntity target) {
    }

    /** Sets a fusion result's event position and refreshes derived position state. */
    public final void setFusionPosition(Vec3 position) {
        setPos(position);
        onFusionPositionAssigned();
    }

    /** Clears or rebuilds subclass caches that are relative to the entity position. */
    protected void onFusionPositionAssigned() {
    }

    /** Returns the array used to rebuild payload bindings after the payload list is cloned. */
    protected UUID payloadArrayIdForFusion() {
        if ("ARRAY".equals(savedParentType) && savedParentArrayId != null) return savedParentArrayId;
        return parent instanceof ArrayObject array ? array.arrayId() : null;
    }

    protected List<? extends EntityPayload> defaultPayload() {
        return List.of();
    }

    /** The world positions covered by this effect's active geometry. */
    public abstract List<BlockPos> listInside();

    @Override
    public AABB bounds() {
        return getBoundingBox();
    }

    protected Map<String, Object> runtimeData() {
        return runtimeData;
    }

    private static void copyRuntimeData(Map<String, Object> source, Map<String, Object> destination) {
        source.forEach((key, value) -> destination.put(key, copyRuntimeValue(value)));
    }

    private static Object copyRuntimeValue(Object value) {
        if (value instanceof CompoundTag tag) return tag.copy();
        if (value instanceof Map<?, ?> map) {
            Map<Object, Object> copy = new HashMap<>();
            map.forEach((key, nested) -> copy.put(key, copyRuntimeValue(nested)));
            return copy;
        }
        if (value instanceof List<?> list) {
            List<Object> copy = new ArrayList<>(list.size());
            list.forEach(nested -> copy.add(copyRuntimeValue(nested)));
            return copy;
        }
        if (value instanceof Set<?> set) {
            Set<Object> copy = new LinkedHashSet<>();
            set.forEach(nested -> copy.add(copyRuntimeValue(nested)));
            return copy;
        }
        if (value instanceof byte[] array) return array.clone();
        if (value instanceof int[] array) return array.clone();
        if (value instanceof long[] array) return array.clone();
        if (value instanceof float[] array) return array.clone();
        if (value instanceof double[] array) return array.clone();
        return value;
    }

    @Override
    public final UUID boundArrayId() {
        return boundArrayId;
    }

    /** Binds this effect to the array that emitted it. */
    public void bindToArray(UUID arrayId) {
        this.boundArrayId = arrayId;
        if (level() instanceof ServerLevel serverLevel) {
            ArrayObject array = serverLevel.getData(ModAttachments.ARRAY_MANAGER).getArrayObj(arrayId);
            if (array != null) {
                setParentIfAbsent(array);
                onBoundToArray(serverLevel, array);
            }
        }
        bindPayloadToArray(arrayId);
    }

    /** Subclass hook after the bound array parent has been resolved. */
    protected void onBoundToArray(ServerLevel level, ArrayObject array) {
    }

    @Override
    public SurfaceFrame currentArrayFrame() {
        return ArrayFrameAccess.current(level(), boundArrayId);
    }

    @Override
    public Object effectParent() {
        return parent();
    }

    /** Returns the array or entity that owns this effect's current activation. */
    public final Object parent() {
        if (!parentBindingAllowed) return null;
        if (parent == null && parentAssigned && "ARRAY".equals(savedParentType)
                && savedParentArrayId != null && level() instanceof ServerLevel serverLevel) {
            parent = serverLevel.getData(ModAttachments.ARRAY_MANAGER)
                    .getArrayObj(savedParentArrayId);
        } else if (parent == null && parentAssigned && "ENTITY".equals(savedParentType)
                && savedParentEntityId != null && level() instanceof ServerLevel serverLevel) {
            parent = serverLevel.getEntity(savedParentEntityId);
        }
        return parent;
    }

    /** Whether a saved parent is expected but has not been resolved yet. */
    public final boolean parentPending() {
        return parentBindingAllowed && parent == null && parentAssigned
                && savedParentType != null && !"NONE".equals(savedParentType);
    }

    private boolean hasMissingSavedArrayParent() {
        return parentBindingAllowed && parentAssigned && "ARRAY".equals(savedParentType)
                && savedParentArrayId != null && parent() == null;
    }

    /** Controls whether array binding may supply a default parent later. */
    public final void setParentBindingAllowed(boolean allowed) {
        parentBindingAllowed = allowed;
        if (!allowed) {
            parent = null;
            parentAssigned = false;
            savedParentType = null;
            savedParentArrayId = null;
            savedParentEntityId = null;
        }
    }

    /** Sets the activation owner; {@code null} deliberately means no owner. */
    public final void setParent(Object parent) {
        if (parent != null && !(parent instanceof ArrayObject) && !(parent instanceof Entity)) {
            throw new IllegalArgumentException("Magic effect parent must be an ArrayObject or Entity");
        }
        this.parent = parent;
        this.parentAssigned = true;
        this.savedParentType = parent == null ? "NONE"
                : parent instanceof ArrayObject ? "ARRAY" : "ENTITY";
        this.savedParentArrayId = parent instanceof ArrayObject array ? array.arrayId() : null;
        this.savedParentEntityId = parent instanceof Entity entity ? entity.getUUID() : null;
    }

    /** Assigns the default array owner without overwriting an explicit owner. */
    protected final void setParentIfAbsent(ArrayObject array) {
        if (parentBindingAllowed && !parentAssigned) {
            setParent(array);
        }
    }

    protected final void setArrayParentIfAbsent(UUID arrayId) {
        if (!parentBindingAllowed || parentAssigned
                || !(level() instanceof ServerLevel serverLevel)) return;
        ArrayObject array = serverLevel.getData(ModAttachments.ARRAY_MANAGER).getArrayObj(arrayId);
        if (array != null) setParent(array);
    }

    @Override
    protected void readAdditionalSaveData(@NotNull CompoundTag tag) {
        if (tag.contains("ParentBindingAllowed")) {
            parentBindingAllowed = tag.getBoolean("ParentBindingAllowed");
        }
        if (tag.contains("ParentType")) {
            parentAssigned = true;
            savedParentType = tag.getString("ParentType");
            savedParentArrayId = tag.hasUUID("ParentArrayId")
                    ? tag.getUUID("ParentArrayId") : null;
            savedParentEntityId = tag.hasUUID("ParentEntityId")
                    ? tag.getUUID("ParentEntityId") : null;
        }
        if (tag.contains("Gravity")) {
            setGravity(tag.getDouble("Gravity"));
        }
        setPayload(EntityPayload.loadPayloadList(tag, PAYLOAD_KEY, defaultPayload()));
    }

    @Override
    protected void addAdditionalSaveData(@NotNull CompoundTag tag) {
        if (!parentBindingAllowed) tag.putBoolean("ParentBindingAllowed", false);
        if (parentAssigned) {
            tag.putString("ParentType", savedParentType == null ? "NONE" : savedParentType);
            if (savedParentArrayId != null) tag.putUUID("ParentArrayId", savedParentArrayId);
            if (savedParentEntityId != null) tag.putUUID("ParentEntityId", savedParentEntityId);
        }
        tag.putDouble("Gravity", gravity);
        initializeDefaultPayload();
        payloadHost.save(tag, PAYLOAD_KEY);
    }

    private void tickPayloads() {
        initializeDefaultPayload();
        payloadHost.tick(this, runtimeData);
        if (isAlive() && !level().isClientSide) syncDirtyClientPayloadStates();
    }

    @Override
    protected void defineSynchedData(SynchedEntityData.@NotNull Builder builder) {
        builder.define(DATA_PAYLOAD, new CompoundTag());
        builder.define(DATA_PAYLOAD_STATES, new CompoundTag());
    }

    @Override
    public void onSyncedDataUpdated(@NotNull EntityDataAccessor<?> key) {
        super.onSyncedDataUpdated(key);
        if (DATA_PAYLOAD.equals(key) && level().isClientSide) {
            loadSyncedPayload();
        } else if (DATA_PAYLOAD_STATES.equals(key) && level().isClientSide) {
            loadSyncedPayloadStates();
        }
    }

    @Override
    public void remove(RemovalReason reason) {
        initializeDefaultPayload();
        payloadHost.onOwnerRemoved(level(), this);
        super.remove(reason);
    }

    public void bindPayloadToArray(UUID arrayId) {
        initializeDefaultPayload();
        payloadHost.bindToArray(level(), arrayId);
    }

    private static CompoundTag payloadTag(List<? extends EntityPayload> payload) {
        CompoundTag tag = new CompoundTag();
        tag.put(PAYLOAD_KEY, EntityPayload.savePayloadList(payload));
        return tag;
    }

    private void loadSyncedPayload() {
        payloadHost.setPayload(EntityPayload.loadPayloadList(
                entityData.get(DATA_PAYLOAD), PAYLOAD_KEY, defaultPayload()));
        loadSyncedPayloadStates();
    }

    private void initializeDefaultPayload() {
        if (payloadHost.initialize(defaultPayload())) {
            entityData.set(DATA_PAYLOAD, payloadTag(payloadHost.payload()));
        }
    }

    private void loadSyncedPayloadStates() {
        CompoundTag states = entityData.get(DATA_PAYLOAD_STATES);
        List<EntityPayload> payload = payloadHost.payload();
        for (int i = 0; i < payload.size(); i++) {
            String key = Integer.toString(i);
            payload.get(i).loadClientState(level(), states.contains(key, Tag.TAG_COMPOUND)
                    ? states.getCompound(key)
                    : new CompoundTag());
        }
    }

    private void syncDirtyClientPayloadStates() {
        List<EntityPayload> payload = payloadHost.payload();
        boolean dirty = false;
        for (EntityPayload op : payload) {
            if (op.hasClientState() && op.consumeClientStateDirty()) dirty = true;
        }
        if (!dirty) return;

        CompoundTag states = new CompoundTag();
        for (int i = 0; i < payload.size(); i++) {
            EntityPayload op = payload.get(i);
            if (op.hasClientState()) states.put(Integer.toString(i), op.saveClientState());
        }
        entityData.set(DATA_PAYLOAD_STATES, states);
    }

    @Override
    public boolean hurt(DamageSource source, float amount) {
        return false;
    }

    @Override
    public boolean isInvulnerableTo(DamageSource source) {
        return true;
    }

    @Override
    public boolean isPickable() {
        return false;
    }

    @Override
    public boolean canBeHitByProjectile() {
        return false;
    }

    @Override
    public boolean canBeCollidedWith() {
        return false;
    }

    @Override
    public boolean isPushable() {
        return false;
    }

    @Override
    public boolean isPushedByFluid() {
        return false;
    }

    @Override
    public PushReaction getPistonPushReaction() {
        return PushReaction.IGNORE;
    }

    @Override
    public boolean skipAttackInteraction(Entity entity) {
        return true;
    }

    @Override
    public void push(Entity entity) {
        // Projection planes never participate in entity pushing.
    }

    @Override
    public void push(Vec3 movement) {
        // Projection planes never participate in entity pushing.
    }

    @Override
    public void push(double x, double y, double z) {
        // Projection planes never participate in entity pushing.
    }

    @Override
    public void move(MoverType type, Vec3 movement) {
        // Wand motion is applied explicitly by tick(); external movement is ignored.
    }
}
