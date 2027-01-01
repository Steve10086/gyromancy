package com.astune.gyromancy.compile.operator;

import com.astune.gyromancy.Gyromancy;
import com.astune.gyromancy.api.array.ArrayObject;
import com.astune.gyromancy.api.array.MagicArrayManager;
import com.astune.gyromancy.api.symbol.PositionedGlyph;
import com.astune.gyromancy.array.compile.CompileDiagnostic;
import com.astune.gyromancy.array.compile.CompileResult;
import com.astune.gyromancy.array.compile.OpDefinition;
import com.astune.gyromancy.array.compile.OpInput;
import com.astune.gyromancy.array.compile.RegisteredOp;
import com.astune.gyromancy.array.compile.opfactory.FactoryOpDefinition;
import com.astune.gyromancy.array.compile.opfactory.OpFactoryArgument;
import com.astune.gyromancy.array.compile.opfactory.OpFactoryArguments;
import com.astune.gyromancy.array.runtime.ArrayEffectLifecycle;
import com.astune.gyromancy.array.runtime.OpRuntimeContext;
import com.astune.gyromancy.array.runtime.RuntimeHandle;
import com.astune.gyromancy.block.RedstoneManaInfusedStoneBricksBlock;
import com.astune.gyromancy.registry.ModAttachments;
import com.astune.gyromancy.symbol.SecretTextSymbol;
import com.astune.gyromancy.symbol.SymbolCatalog;
import com.mojang.serialization.Codec;
import com.mojang.serialization.codecs.RecordCodecBuilder;
import net.minecraft.resources.ResourceLocation;
import net.minecraft.server.level.ServerLevel;
import net.minecraft.world.level.Level;
import net.minecraft.world.phys.Vec3;

import java.util.ArrayList;
import java.util.HashMap;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.UUID;
import java.util.stream.Collectors;

/**
 * Timed trigger operator ({@code curl} + binary {@code secret_text} delay):
 * structured like {@link LoopOp} ({@link PersistentOp} + {@link EntityPayloadContributor})
 * while semantically belonging to the Trigger category (start-signal on reaching
 * the target tick).
 *
 * <p>Countdown progress is persisted in {@link ArrayObject#scratchData()} (and in
 * the entity payload codec when attached to an entity) so reloading a world or
 * chunk never restarts an already-running timer. While waiting to fire, this
 * operator suppresses its own subtree's glyphs on {@link RedstoneManaInfusedStoneBricksBlock}
 * so the redstone signal turns on cleanly when the trigger fires.</p>
 */
@RegisteredOp
public final class TimedTriggerOp extends OnEntityTickOp
        implements PersistentOp, EntityPayloadContributor {
    public static final ResourceLocation ID =
            ResourceLocation.fromNamespaceAndPath(Gyromancy.MODID, "timed_trigger");
    private static final ResourceLocation CURL_SYMBOL =
            ResourceLocation.fromNamespaceAndPath(Gyromancy.MODID, "curl");

    private static final String RUNTIME_KEY_PREFIX = "__timed_trigger_runtime:";
    public static final String FIRE_TICK_KEY_PREFIX = "__timed_trigger_fire_tick:";
    public static final String FIRED_KEY_PREFIX = "__timed_trigger_fired:";
    public static final String DORMANT_KEY_PREFIX = "__timed_trigger_dormant:";

    public static final Codec<TimedTriggerOp> CODEC = RecordCodecBuilder.create(instance -> instance.group(
            Codec.INT.optionalFieldOf("delay_ticks", 1).forGetter(op -> op.delayTicks),
            Codec.INT.optionalFieldOf("elapsed_ticks", 0).forGetter(op -> op.payloadElapsedTicks),
            Codec.BOOL.optionalFieldOf("triggered", false).forGetter(op -> op.payloadTriggered)
    ).apply(instance, TimedTriggerOp::fromPayloadCodec));

    public static final OpDefinition DEFINITION = FactoryOpDefinition.create(ID,
            (context, boundary, matchedInputs, inputs, arguments) ->
                    create(boundary, matchedInputs, inputs, arguments));

    private static CompileResult<CompiledOp> create(PositionedGlyph boundary,
                                                    List<OpInput> matchedInputs,
                                                    List<OpInput> inputs,
                                                    OpFactoryArguments arguments) {
        int delayTicks = decodeBinaryDelay(arguments);
        if (delayTicks <= 0) {
            return new CompileResult.Failure<>(List.of(new CompileDiagnostic(
                    "invalid_timed_trigger_delay",
                    "Timed trigger requires at least one secret-text rune")));
        }
        List<OpInput> effectInputs = arguments.all("effects").stream()
                .map(OpFactoryArgument::originalInput)
                .toList();
        return new CompileResult.Success<>(new TimedTriggerOp(
                boundary, matchedInputs, inputs, delayTicks, effectInputs));
    }

    /** Decodes secret-text runes using the same binary bitmask convention as SecretTextOp/ShapeOp. */
    public static int decodeBinaryDelay(OpFactoryArguments arguments) {
        int mask = 0;
        for (OpFactoryArgument argument : arguments.all("delay")) {
            if (!(argument.originalInput() instanceof OpInput.Rune rune)) continue;
            SecretTextSymbol secret = SecretTextSymbol.fromId(rune.glyph().symbolId());
            if (secret == null) continue;
            mask |= 1 << secret.type().ordinal();
        }
        return mask;
    }

    private final PositionedGlyph boundary;
    private final List<OpInput> matchedInputs;
    private final List<OpInput> inputs;
    private final int delayTicks;
    private final List<OpInput> effectInputs;
    private final List<Integer> effectIndices;
    private PositionedGlyph referenceRootGlyph;
    private UUID boundArrayId;
    private boolean assignedAsEntityPayload;
    private int payloadElapsedTicks;
    private boolean payloadTriggered;
    private final List<ActiveRun> payloadRuns = new ArrayList<>();

    private static TimedTriggerOp fromPayloadCodec(int delayTicks, int elapsedTicks, boolean triggered) {
        TimedTriggerOp op = new TimedTriggerOp(null, List.of(), List.of(), Math.max(1, delayTicks), List.of());
        op.payloadElapsedTicks = Math.max(0, elapsedTicks);
        op.payloadTriggered = triggered;
        return op;
    }

    private TimedTriggerOp(PositionedGlyph boundary, List<OpInput> matchedInputs,
                           List<OpInput> inputs, int delayTicks, List<OpInput> effectInputs) {
        this.boundary = boundary;
        this.matchedInputs = List.copyOf(matchedInputs);
        this.inputs = List.copyOf(inputs);
        this.delayTicks = Math.max(1, delayTicks);
        this.effectInputs = List.copyOf(effectInputs);
        this.effectIndices = indicesOfIdentity(this.inputs, this.effectInputs);
    }

    private static List<Integer> indicesOfIdentity(List<OpInput> inputs, List<OpInput> targets) {
        List<Integer> indices = new ArrayList<>(targets.size());
        for (OpInput target : targets) {
            int found = -1;
            for (int index = 0; index < inputs.size(); index++) {
                if (inputs.get(index) == target) {
                    found = index;
                    break;
                }
            }
            indices.add(found);
        }
        return List.copyOf(indices);
    }

    public int delayTicks() {
        return delayTicks;
    }

    public List<OpInput> matchedInputs() {
        return matchedInputs;
    }

    @Override
    public ResourceLocation id() {
        return ID;
    }

    @Override
    public ResourceLocation typeId() {
        return ID;
    }

    @Override
    protected Codec<TimedTriggerOp> codec() {
        return CODEC;
    }

    @Override
    public PositionedGlyph boundary() {
        return boundary;
    }

    @Override
    public List<OpInput> inputs() {
        return inputs;
    }

    @Override
    public int color() {
        return SymbolCatalog.glyphColorFor(CURL_SYMBOL);
    }

    @Override
    public TimedTriggerOp copyWithInputs(List<OpInput> inputs) {
        List<OpInput> resolvedEffects = new ArrayList<>(effectIndices.size());
        for (int index : effectIndices) {
            if (index < 0 || index >= inputs.size()
                    || !(inputs.get(index) instanceof OpInput.Op)) {
                throw new IllegalStateException("TimedTrigger effect binding moved");
            }
            resolvedEffects.add(inputs.get(index));
        }
        return new TimedTriggerOp(boundary, matchedInputs, inputs, delayTicks, resolvedEffects);
    }

    @Override
    public void contributeEntityPayloads(List<EntityPayload> payloads, OpRuntimeContext context) {
        assignedAsEntityPayload = true;
        payloads.add(this);
    }

    @Override
    public void bindToArray(UUID arrayId) {
        boundArrayId = arrayId;
    }

    @Override
    public RuntimeHandle activate(OpRuntimeContext context) {
        if (context != null && referenceRootGlyph == null && context.arrayRootGlyph() != null) {
            referenceRootGlyph = context.arrayRootGlyph();
        }
        long now = gameTime(context);
        String keyId = stateKeyId();
        Map<String, Object> existingScratch = context != null && context.array() != null
                ? context.array().scratchData() : Map.of();

        boolean alreadyFired = Boolean.TRUE.equals(existingScratch.get(FIRED_KEY_PREFIX + keyId));
        long fireTick;
        Object savedFireTick = existingScratch.get(FIRE_TICK_KEY_PREFIX + keyId);
        if (savedFireTick instanceof Number number) {
            fireTick = number.longValue();
        } else {
            fireTick = now + delayTicks;
        }

        TimedRuntime runtime = new TimedRuntime(fireTick, alreadyFired);
        Map<String, Object> scratch = new HashMap<>();
        scratch.put(RUNTIME_KEY_PREFIX + keyId, runtime);
        scratch.put(FIRE_TICK_KEY_PREFIX + keyId, fireTick);
        scratch.put(FIRED_KEY_PREFIX + keyId, alreadyFired);

        if (alreadyFired) {
            // World reload after this trigger already fired: resume children immediately.
            fireChildren(context, runtime, scratch);
        } else if (now >= fireTick) {
            runtime.fired = true;
            scratch.put(FIRED_KEY_PREFIX + keyId, true);
            fireChildren(context, runtime, scratch);
        } else {
            String dormant = encodeSubtreeGlyphIds();
            if (!dormant.isEmpty()) {
                scratch.put(DORMANT_KEY_PREFIX + keyId, dormant);
            }
        }
        return new RuntimeHandle(scratch);
    }

    @Override
    public void tick(OpRuntimeContext context, Map<String, Object> scratchData) {
        if (assignedAsEntityPayload) return;
        TimedRuntime runtime = runtime(scratchData);
        if (runtime == null) return;

        long now = gameTime(context);
        if (!runtime.fired && now >= runtime.fireTick) {
            runtime.fired = true;
            Map<String, Object> childScratch = new HashMap<>();
            fireChildren(context, runtime, childScratch);
            persistFiredState(context, childScratch);
            return;
        }

        if (runtime.fired) {
            ArrayObject array = resolveArray(context);
            for (ActiveRun run : List.copyOf(runtime.runs)) {
                run.op.tick(run.context, run.scratch);
                bindRun(array, run);
            }
        }
    }

    @Override
    public boolean isAlive(OpRuntimeContext context, Map<String, Object> scratchData) {
        TimedRuntime runtime = runtime(scratchData);
        if (runtime == null) return false;
        if (!runtime.fired) return true;
        if (runtime.runs.isEmpty()) return true;
        for (ActiveRun run : runtime.runs) {
            if (run.op.isAlive(run.context, run.scratch)) return true;
        }
        return false;
    }

    @Override
    public void deactivate(OpRuntimeContext context, Map<String, Object> scratchData) {
        TimedRuntime runtime = runtime(scratchData);
        if (runtime != null) {
            for (ActiveRun run : List.copyOf(runtime.runs)) {
                run.op.deactivate(run.context, run.scratch);
            }
            runtime.runs.clear();
        }
        deactivatePayloadRuns(context);
    }

    @Override
    public void onEntityTick(EntityTickContext ctx) {
        if (ctx.isClientSide()) return;
        if (payloadTriggered) {
            for (ActiveRun run : List.copyOf(payloadRuns)) {
                run.op.tick(run.context, run.scratch);
            }
            return;
        }
        payloadElapsedTicks++;
        if (payloadElapsedTicks < delayTicks) return;
        payloadTriggered = true;

        if (!(ctx.level() instanceof ServerLevel level)) return;
        ArrayObject array = boundArrayId == null ? null
                : level.getData(ModAttachments.ARRAY_MANAGER).getArrayObj(boundArrayId);
        Vec3 emissionNormal = ctx.arrayFrame() != null
                ? ctx.arrayFrame().normal()
                : array != null ? array.rootCircleGlyph().surface().normal() : new Vec3(0.0, 1.0, 0.0);
        PositionedGlyph rootGlyph = referenceRootGlyph != null
                ? referenceRootGlyph : array != null ? array.rootCircleGlyph() : boundary;
        OpRuntimeContext runtimeCtx = new OpRuntimeContext(level, this, ctx.position(), emissionNormal)
                .withParent(ctx.owner());
        if (array != null && rootGlyph != null) {
            runtimeCtx = runtimeCtx.withArray(array, rootGlyph);
        }
        for (PersistentOp child : resolvedChildren()) {
            OpRuntimeContext childCtx = runtimeCtx.forOp(child);
            RuntimeHandle handle = child.activate(childCtx);
            ActiveRun run = new ActiveRun(child, childCtx, new HashMap<>(handle.scratchData()));
            payloadRuns.add(run);
            if (array != null) {
                ArrayEffectLifecycle.bindEmittedEntities(level, array.arrayId(), run.scratch);
            }
        }
    }

    @Override
    public void onOwnerRemoved(Level level) {
        OpRuntimeContext context = level instanceof ServerLevel serverLevel
                ? new OpRuntimeContext(serverLevel, this) : null;
        deactivatePayloadRuns(context);
    }

    private void deactivatePayloadRuns(OpRuntimeContext context) {
        for (ActiveRun run : List.copyOf(payloadRuns)) {
            run.op.deactivate(run.context != null ? run.context : context, run.scratch);
        }
        payloadRuns.clear();
    }

    private void fireChildren(OpRuntimeContext context, TimedRuntime runtime,
                              Map<String, Object> scratchOut) {
        if (context == null) return;
        ArrayObject array = resolveArray(context);
        for (PersistentOp child : resolvedChildren()) {
            OpRuntimeContext childCtx = childContext(context, array).forOp(child);
            RuntimeHandle handle = child.activate(childCtx);
            Map<String, Object> runScratch = new HashMap<>(handle.scratchData());
            ActiveRun run = new ActiveRun(child, childCtx, runScratch);
            runtime.runs.add(run);
            // Propagate any nested TimedTrigger persistence/dormant keys up to the array scratch map.
            for (Map.Entry<String, Object> entry : runScratch.entrySet()) {
                String k = entry.getKey();
                if (k.startsWith(FIRE_TICK_KEY_PREFIX)
                        || k.startsWith(FIRED_KEY_PREFIX)
                        || k.startsWith(DORMANT_KEY_PREFIX)) {
                    scratchOut.put(k, entry.getValue());
                }
            }
            bindRun(array, run);
        }
    }

    private void persistFiredState(OpRuntimeContext context, Map<String, Object> childScratch) {
        if (context == null || context.level() == null) return;
        ServerLevel level = context.level();
        ArrayObject array = resolveArray(context);
        if (array == null) return;

        String keyId = stateKeyId();
        MagicArrayManager manager = level.getData(ModAttachments.ARRAY_MANAGER);
        ArrayObject latest = manager.getArrayObj(array.arrayId());
        if (latest == null) return;

        Map<String, Object> updated = new HashMap<>(latest.scratchData());
        updated.put(FIRED_KEY_PREFIX + keyId, true);
        updated.remove(DORMANT_KEY_PREFIX + keyId);
        updated.putAll(childScratch);
        manager.setArrayScratchData(latest.arrayId(), Map.copyOf(updated));

        ArrayObject synced = manager.getArrayObj(latest.arrayId());
        if (synced != null) {
            RedstoneManaInfusedStoneBricksBlock.syncForArray(level, synced);
        }
    }

    /** Clears persisted countdown keys so a parent LoopOp can start a fresh delay cycle. */
    void clearPersistedState(OpRuntimeContext context) {
        if (context == null || context.level() == null) return;
        ServerLevel level = context.level();
        ArrayObject array = resolveArray(context);
        if (array == null) return;

        String keyId = stateKeyId();
        MagicArrayManager manager = level.getData(ModAttachments.ARRAY_MANAGER);
        ArrayObject latest = manager.getArrayObj(array.arrayId());
        if (latest == null) return;

        Map<String, Object> updated = new HashMap<>(latest.scratchData());
        boolean changed = updated.remove(FIRED_KEY_PREFIX + keyId) != null;
        changed |= updated.remove(FIRE_TICK_KEY_PREFIX + keyId) != null;
        changed |= updated.remove(DORMANT_KEY_PREFIX + keyId) != null;
        if (changed) {
            manager.setArrayScratchData(latest.arrayId(), Map.copyOf(updated));
        }
    }

    private List<PersistentOp> resolvedChildren() {
        List<PersistentOp> children = new ArrayList<>();
        for (OpInput input : effectInputs) {
            if (input instanceof OpInput.Op op && op.operator() instanceof PersistentOp persistent) {
                children.add(persistent);
            }
        }
        return children;
    }

    private TimedRuntime runtime(Map<String, Object> scratchData) {
        if (scratchData == null) return null;
        Object value = scratchData.get(RUNTIME_KEY_PREFIX + stateKeyId());
        return value instanceof TimedRuntime runtime ? runtime : null;
    }

    private String stateKeyId() {
        return boundary != null ? boundary.glyphUuid().toString() : "detached";
    }

    private String encodeSubtreeGlyphIds() {
        Set<UUID> ids = new LinkedHashSet<>();
        collectSubtreeGlyphIds(this, ids);
        return ids.stream().map(UUID::toString).collect(Collectors.joining(","));
    }

    private static void collectSubtreeGlyphIds(CompiledOp op, Set<UUID> out) {
        if (op == null) return;
        if (op.boundary() != null) {
            out.add(op.boundary().glyphUuid());
        }
        for (OpInput input : op.inputs()) {
            switch (input) {
                case OpInput.Rune rune -> out.add(rune.glyph().glyphUuid());
                case OpInput.Op child -> collectSubtreeGlyphIds(child.operator(), out);
                case OpInput.RawGroup raw -> {
                    if (raw.boundary() != null) out.add(raw.boundary().glyphUuid());
                }
            }
        }
    }

    /** Extracts all glyph UUIDs suppressed by not-yet-fired TimedTriggerOps in an array's scratch map. */
    public static Set<UUID> dormantGlyphIds(Map<String, Object> scratchData) {
        if (scratchData == null || scratchData.isEmpty()) return Set.of();
        Set<UUID> dormant = new LinkedHashSet<>();
        for (Map.Entry<String, Object> entry : scratchData.entrySet()) {
            if (!entry.getKey().startsWith(DORMANT_KEY_PREFIX)) continue;
            if (!(entry.getValue() instanceof String csv) || csv.isEmpty()) continue;
            for (String token : csv.split(",")) {
                if (token.isEmpty()) continue;
                try {
                    dormant.add(UUID.fromString(token));
                } catch (IllegalArgumentException ignored) {
                }
            }
        }
        return dormant;
    }

    /** Collects world block positions touched by an array's glyphs, optionally skipping dormant timed triggers. */
    public static Set<net.minecraft.core.BlockPos> touchedBlockPositions(ArrayObject array, boolean excludeDormant) {
        Set<net.minecraft.core.BlockPos> positions = new LinkedHashSet<>();
        if (array == null) return positions;
        Set<UUID> dormant = excludeDormant ? dormantGlyphIds(array.scratchData()) : Set.of();
        collectGlyphBlockPositions(array.rootCircleGlyph(), dormant, positions);
        for (PositionedGlyph glyph : array.allBoundGlyphs()) {
            collectGlyphBlockPositions(glyph, dormant, positions);
        }
        return positions;
    }

    private static void collectGlyphBlockPositions(PositionedGlyph glyph, Set<UUID> dormant,
                                                   Set<net.minecraft.core.BlockPos> out) {
        if (glyph == null || glyph.sourceCanvasId().isPresent()) return;
        if (!dormant.isEmpty() && dormant.contains(glyph.glyphUuid())) return;
        for (com.astune.gyromancy.api.symbol.PixelPos pixel : glyph.pixels()) {
            out.add(pixel.pos().immutable());
        }
    }

    private ArrayObject resolveArray(OpRuntimeContext context) {
        if (context == null) return null;
        if (context.array() != null) return context.array();
        if (context.level() == null) return null;
        MagicArrayManager manager = context.level().getData(ModAttachments.ARRAY_MANAGER);
        if (boundArrayId != null) {
            ArrayObject byId = manager.getArrayObj(boundArrayId);
            if (byId != null) return byId;
        }
        if (boundary != null) {
            return manager.getArrayForGlyph(boundary.glyphUuid());
        }
        return null;
    }

    private OpRuntimeContext childContext(OpRuntimeContext context, ArrayObject array) {
        OpRuntimeContext base = context == null ? OpRuntimeContext.empty() : context;
        OpRuntimeContext childCtx = base.forOp(this);
        if (array == null) return childCtx;
        PositionedGlyph rootGlyph = base.arrayRootGlyph() != null
                ? base.arrayRootGlyph()
                : referenceRootGlyph != null ? referenceRootGlyph : array.rootCircleGlyph();
        return childCtx.withArray(array, rootGlyph);
    }

    private static void bindRun(ArrayObject array, ActiveRun run) {
        if (array == null || !(run.context.level() instanceof ServerLevel level)) return;
        ArrayEffectLifecycle.bindEmittedEntities(level, array.arrayId(), run.scratch);
    }

    private static long gameTime(OpRuntimeContext context) {
        return context == null || context.level() == null ? 0L : context.level().getGameTime();
    }

    private static final class TimedRuntime {
        private final long fireTick;
        private boolean fired;
        private final List<ActiveRun> runs = new ArrayList<>();

        private TimedRuntime(long fireTick, boolean fired) {
            this.fireTick = fireTick;
            this.fired = fired;
        }
    }

    private record ActiveRun(PersistentOp op, OpRuntimeContext context,
                             Map<String, Object> scratch) {}
}
