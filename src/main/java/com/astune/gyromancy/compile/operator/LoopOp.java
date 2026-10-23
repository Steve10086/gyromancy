package com.astune.gyromancy.compile.operator;

import com.astune.gyromancy.Gyromancy;
import com.astune.gyromancy.api.array.ArrayObject;
import com.astune.gyromancy.api.array.MagicArrayManager;
import com.astune.gyromancy.api.element.ElementType;
import com.astune.gyromancy.api.element.ManaElements;
import com.astune.gyromancy.api.geometry.SurfaceFrame;
import com.astune.gyromancy.api.symbol.PositionedGlyph;
import com.astune.gyromancy.entity.projection.ProjectionSurfaceEntity;
import com.astune.gyromancy.array.compile.ArrayManaCost;
import com.astune.gyromancy.array.compile.CompileResult;
import com.astune.gyromancy.array.compile.LocalCompileContext;
import com.astune.gyromancy.array.compile.LocalCompileResult;
import com.astune.gyromancy.array.compile.OpDefinition;
import com.astune.gyromancy.array.compile.OpInput;
import com.astune.gyromancy.array.compile.OpInputMatcher;
import com.astune.gyromancy.array.compile.RegisteredOp;
import com.astune.gyromancy.array.runtime.ArrayEffectLifecycle;
import com.astune.gyromancy.array.runtime.OpRuntimeContext;
import com.astune.gyromancy.array.runtime.OpRuntimeFailure;
import com.astune.gyromancy.array.runtime.RuntimeHandle;
import com.astune.gyromancy.registry.ModAttachments;
import com.astune.gyromancy.symbol.SymbolCatalog;
import com.mojang.serialization.Codec;
import net.minecraft.resources.ResourceLocation;
import net.minecraft.server.level.ServerLevel;
import net.minecraft.util.RandomSource;
import net.minecraft.world.entity.Entity;
import net.minecraft.world.level.Level;
import net.minecraft.world.phys.Vec3;

import java.util.ArrayList;
import java.util.HashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.UUID;

@RegisteredOp
public final class LoopOp extends OnEntityTickOp implements PersistentOp,
        EntityPayloadContributor {
    private static final int MIN_INTERVAL = 5;
    private static final int MAX_INTERVAL = 40;
    private static final int FULL_CHECK_INTERVAL = 5;
    private static final String RUNTIME_KEY = "__loop_runtime";
    private static final List<OpInputMatcher> CHILD_MATCHERS =
            List.of(OpInputMatcher.op(PersistentOp.class));

    public static final ResourceLocation ID =
            ResourceLocation.fromNamespaceAndPath(Gyromancy.MODID, "loop");
    private static final ResourceLocation LOOP_SYMBOL =
            ResourceLocation.fromNamespaceAndPath(Gyromancy.MODID, "loop");
    public static final Codec<LoopOp> CODEC = Codec.unit(LoopOp::new);

    public static final OpDefinition DEFINITION = new OpDefinition() {
        @Override
        public ResourceLocation id() {
            return ID;
        }

        @Override
        public List<OpInputMatcher> match() {
            return List.of(OpInputMatcher.rune("loop"));
        }

        @Override
        public List<OpInputMatcher> accepted() {
            return CHILD_MATCHERS;
        }

        @Override
        public CompileResult<CompiledOp> compile(PositionedGlyph boundary,
                                                  List<OpInput> matchedInputs,
                                                  List<OpInput> inputs) {
            List<OpInput> children = inputs.stream()
                    .filter(OpInput.Op.class::isInstance)
                    .toList();
            if (children.size() != 1) {
                return new CompileResult.Failure<>(List.of(
                        new com.astune.gyromancy.array.compile.CompileDiagnostic(
                                children.isEmpty() ? "missing_loop_effect" : "multiple_loop_effects",
                                "Loop requires exactly one nested persistent effect")));
            }
            return new CompileResult.Success<>(new LoopOp(
                    boundary, matchedInputs, inputs, children.getFirst()));
        }
    };

    private final PositionedGlyph boundary;
    private final List<OpInput> matchedInputs;
    private final List<OpInput> inputs;
    private final OpInput childInput;
    private PositionedGlyph referenceRootGlyph;
    private UUID boundArrayId;
    private boolean assignedAsEntityPayload;
    private LoopRuntime payloadRuntime;

    /** Payload-only instance created when an entity is loaded from NBT. */
    private LoopOp() {
        this(null, List.of(), List.of(), null);
    }

    private LoopOp(PositionedGlyph boundary, List<OpInput> matchedInputs,
                   List<OpInput> inputs, OpInput childInput) {
        this.boundary = boundary;
        this.matchedInputs = List.copyOf(matchedInputs);
        this.inputs = List.copyOf(inputs);
        this.childInput = childInput;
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
    protected Codec<LoopOp> codec() {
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

    public List<OpInput> matchedInputs() {
        return matchedInputs;
    }

    @Override
    public LocalCompileResult localCompile(LocalCompileContext context) {
        if (childInput == null) {
            return LocalCompileResult.failure("missing_loop_effect",
                    "Loop requires exactly one nested persistent effect");
        }
        OpInput materialized = context.materialize(childInput);
        if (!(materialized instanceof OpInput.Op child)
                || !(child.operator() instanceof PersistentOp)) {
            return LocalCompileResult.failure("loop_child_not_persistent",
                    "Loop requires a PersistentOp after local compilation");
        }

        List<OpInput> materializedInputs = inputs.stream()
                .map(input -> input == childInput ? materialized : context.materialize(input))
                .toList();
        return LocalCompileResult.success(new LoopOp(
                boundary, matchedInputs, materializedInputs, materialized));
    }

    @Override
    public int color() {
        return SymbolCatalog.glyphColorFor(LOOP_SYMBOL);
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
        PersistentOp child = child(context);
        if (child == null) return new RuntimeHandle(Map.of());

        LoopRuntime runtime = new LoopRuntime(child,
                concurrentCap(context == null ? null : context.array(), child));
        runtime.nextFireTick = gameTime(context);
        RuntimeHandle first = fire(context, runtime);
        Map<String, Object> scratch = new HashMap<>();
        if (first != null) scratch.putAll(first.scratchData());
        scratch.put(RUNTIME_KEY, runtime);
        runtime.nextFireTick = gameTime(context) + intervalTicks(context, runtime);
        return new RuntimeHandle(scratch);
    }

    @Override
    public void tick(OpRuntimeContext context, Map<String, Object> scratchData) {
        if (assignedAsEntityPayload) return;
        LoopRuntime runtime = runtime(scratchData);
        if (runtime == null) return;
        tickRuntime(context, runtime);
    }

    @Override
    public boolean isAlive(OpRuntimeContext context, Map<String, Object> scratchData) {
        LoopRuntime runtime = runtime(scratchData);
        return runtime != null && !runtime.runs.isEmpty();
    }

    @Override
    public void deactivate(OpRuntimeContext context, Map<String, Object> scratchData) {
        LoopRuntime runtime = runtime(scratchData);
        if (runtime == null) runtime = payloadRuntime;
        if (runtime != null) deactivateRuns(context, runtime);
        payloadRuntime = null;
    }

    @Override
    public void onEntityTick(EntityTickContext ctx) {
        if (ctx.isClientSide() || boundArrayId == null || childInput == null) return;
        if (!(ctx.level() instanceof ServerLevel level)) return;

        ArrayObject array = level.getData(ModAttachments.ARRAY_MANAGER).getArrayObj(boundArrayId);
        if (array == null) return;

        PersistentOp child = child(null);
        if (child == null) return;
        if (payloadRuntime == null) {
            payloadRuntime = new LoopRuntime(child, concurrentCap(array, child));
            payloadRuntime.nextFireTick = level.getGameTime();
        }

        Vec3 emissionNormal = ctx.arrayFrame() == null
                ? array.rootCircleGlyph().surface().normal() : ctx.arrayFrame().normal();
        PositionedGlyph rootGlyph = referenceRootGlyph != null
                ? referenceRootGlyph : array.rootCircleGlyph();
        OpRuntimeContext context = new OpRuntimeContext(
                level, this, ctx.position(), emissionNormal)
                .withArray(array, rootGlyph)
                .withParent(ctx.owner());
        tickRuntime(context, payloadRuntime);
    }

    @Override
    public void onOwnerRemoved(Level level) {
        if (payloadRuntime == null) return;
        OpRuntimeContext context = level instanceof ServerLevel serverLevel
                ? new OpRuntimeContext(serverLevel, this) : null;
        deactivateRuns(context, payloadRuntime);
        payloadRuntime = null;
    }

    private void tickRuntime(OpRuntimeContext context, LoopRuntime runtime) {
        long now = gameTime(context);
        ArrayObject array = context != null ? context.array() : null;
        if (array == null && context != null && context.level() != null && boundArrayId != null) {
            array = context.level().getData(ModAttachments.ARRAY_MANAGER)
                    .getArrayObj(boundArrayId);
        }

        for (ActiveRun run : List.copyOf(runtime.runs)) {
            run.op.tick(run.context, run.scratch);
            bindRun(array, run);
        }

        boolean wasFull = runtime.runs.size() >= runtime.cap;
        if (now - runtime.lastFullCheckTick >= FULL_CHECK_INTERVAL) {
            runtime.lastFullCheckTick = now;
            reapDead(context, runtime);
            if (wasFull && runtime.runs.size() < runtime.cap) {
                runtime.nextFireTick = now + intervalTicks(context, runtime);
            }
        }

        if (runtime.runs.size() < runtime.cap && now >= runtime.nextFireTick) {
            fire(context, runtime);
            runtime.nextFireTick = now + intervalTicks(context, runtime);
        }
    }

    private RuntimeHandle fire(OpRuntimeContext context, LoopRuntime runtime) {
        if (context == null || runtime.child == null) return null;
        OpRuntimeContext childContext = childContext(context).forOp(runtime.child);
        logLoopPosition(assignedAsEntityPayload ? "payload-fire" : "fire",
                boundary, childContext, runtime.child);
        RuntimeHandle handle = runtime.child.activate(childContext);
        ActiveRun run = new ActiveRun(runtime.child, childContext,
                new HashMap<>(handle.scratchData()), gameTime(context));
        runtime.runs.add(run);
        bindRun(context == null ? null : context.array(), run);
        return handle;
    }

    private static void logLoopPosition(String phase, PositionedGlyph loopGlyph,
                                        OpRuntimeContext context, CompiledOp child) {
        if (context == null) {
            Gyromancy.LOGGER.debug("[LoopPos] {} context=null", phase);
            return;
        }
        PositionedGlyph childGlyph = child == null ? null : child.boundary();
        ArrayObject array = context.array();
        PositionedGlyph root = context.arrayRootGlyph();
        Vec3 loopPosition = loopGlyph == null ? null : context.livePositionFor(loopGlyph);
        Vec3 childPosition = childGlyph == null ? null : context.livePositionFor(childGlyph);
        Gyromancy.LOGGER.debug(
                "[LoopPos] {} array={} origin={} normal={} rootGlyph={} loopGlyph={} loopPos={}",
                phase,
                array == null ? "none" : array.arrayId(),
                ArrayPositionDebug.vec(context.origin()),
                ArrayPositionDebug.vec(context.normal()),
                root == null ? "none"
                        : root.glyphId() + ":" + ArrayPositionDebug.vec(root.center()),
                loopGlyph == null ? "none"
                        : loopGlyph.glyphId() + ":" + ArrayPositionDebug.vec(loopGlyph.center()),
                ArrayPositionDebug.vec(loopPosition));
        if (childGlyph != null) {
            Gyromancy.LOGGER.debug(
                    "[LoopPos]   child={} childGlyph={} childPos={} childNormal={}",
                    child == null ? "none" : child.getClass().getSimpleName(),
                    childGlyph.glyphId() + ":" + ArrayPositionDebug.vec(childGlyph.center()),
                    ArrayPositionDebug.vec(childPosition),
                    ArrayPositionDebug.vec(context.normalFor(childGlyph)));
        }
        if (root != null) {
            Gyromancy.LOGGER.debug(
                    "[LoopPos]   activationFrame={} liveFrame={}",
                    context.activationFrame() == null
                            ? "none" : ArrayPositionDebug.vec(context.activationFrame().origin()),
                    ArrayPositionDebug.vec(context.frameFor(root).origin()));
        }
        if (array == null || context.level() == null) return;
        array.rootCircleGlyph().sourceCanvasId().ifPresent(canvasId -> {
            Entity entity = context.level().getEntity(canvasId);
            if (entity == null) {
                Gyromancy.LOGGER.debug("[LoopPos]   sourceCanvas={} not-loaded", canvasId);
                return;
            }
            Gyromancy.LOGGER.debug(
                    "[LoopPos]   sourceCanvas={} type={} entityPos={} blockPos={} playerToCanvas={}",
                    canvasId, entity.getClass().getSimpleName(),
                    ArrayPositionDebug.vec(entity.position()), entity.blockPosition(),
                    ArrayPositionDebug.playerDistance(context.level(), entity.position()));
            if (!(entity instanceof ProjectionSurfaceEntity projection)) return;
            SurfaceFrame frame = projection.surfaceFrame();
            Gyromancy.LOGGER.debug(
                    "[LoopPos]   projectionFrame={} size={} worldWidth={} worldHeight={}",
                    ArrayPositionDebug.frame(frame), projection.projectionSize(),
                    projection.worldWidth(), projection.worldHeight());
            if (loopPosition != null) {
                double localU = loopPosition.subtract(projection.position())
                        .dot(frame.axisU());
                double localV = loopPosition.subtract(projection.position())
                        .dot(frame.axisV());
                Gyromancy.LOGGER.debug(
                        "[LoopPos]   loopLocalUV=({}, {}) playerToLoop={}",
                        String.format(Locale.ROOT, "%.4f", localU),
                        String.format(Locale.ROOT, "%.4f", localV),
                        ArrayPositionDebug.playerDistance(context.level(), loopPosition));
            }
            ArrayObject firstOrder = ArrayPositionDebug.array(
                    context.level(), projection.boundArrayId());
            Gyromancy.LOGGER.debug(
                    "[LoopPos]   firstOrderArray={} canvasToFirstOrder={} loopToFirstOrder={} childToFirstOrder={}",
                    ArrayPositionDebug.array(firstOrder),
                    firstOrder == null ? "none"
                            : entity.position().distanceTo(
                                    firstOrder.rootCircleGlyph().center()),
                    firstOrder == null || loopPosition == null ? "none"
                            : loopPosition.distanceTo(firstOrder.rootCircleGlyph().center()),
                    firstOrder == null || childPosition == null ? "none"
                            : childPosition.distanceTo(firstOrder.rootCircleGlyph().center()));
        });
    }

    private void reapDead(OpRuntimeContext context, LoopRuntime runtime) {
        for (ActiveRun run : List.copyOf(runtime.runs)) {
            if (run.op.isAlive(run.context, run.scratch)) continue;
            run.op.deactivate(run.context, run.scratch);
            runtime.runs.remove(run);
        }
    }

    private void deactivateRuns(OpRuntimeContext context, LoopRuntime runtime) {
        for (ActiveRun run : List.copyOf(runtime.runs)) {
            run.op.deactivate(run.context, run.scratch);
        }
        runtime.runs.clear();
    }

    private void bindRun(ArrayObject array, ActiveRun run) {
        if (array == null || !(run.context.level() instanceof ServerLevel level)) return;
        ArrayEffectLifecycle.bindEmittedEntities(level, array.arrayId(), run.scratch);
    }

    private LoopRuntime runtime(Map<String, Object> scratchData) {
        Object value = scratchData == null ? null : scratchData.get(RUNTIME_KEY);
        return value instanceof LoopRuntime runtime ? runtime : null;
    }

    private PersistentOp child(OpRuntimeContext context) {
        if (!(childInput instanceof OpInput.Op child)
                || !(child.operator() instanceof PersistentOp persistent)) {
            if (context != null) {
                OpRuntimeFailure.terminate(context, this, OpRuntimeFailure.Kind.RUNTIME_ERROR,
                        "Loop requires a PersistentOp after static compilation");
            }
            return null;
        }
        return persistent;
    }

    private OpRuntimeContext childContext(OpRuntimeContext context) {
        OpRuntimeContext base = context == null ? OpRuntimeContext.empty() : context;
        ArrayObject array = null;
        if (base.level() != null) {
            MagicArrayManager manager = base.level().getData(ModAttachments.ARRAY_MANAGER);
            if (boundArrayId != null) array = manager.getArrayObj(boundArrayId);
            if (array == null && boundary != null) {
                array = manager.getArrayForGlyph(boundary.glyphUuid());
            }
        }
        if (array == null) array = base.array();

        OpRuntimeContext childContext = base.forOp(this);
        if (array == null) return childContext;

        PositionedGlyph rootGlyph = base.arrayRootGlyph() != null
                ? base.arrayRootGlyph()
                : referenceRootGlyph != null ? referenceRootGlyph : array.rootCircleGlyph();
        return childContext.withArray(array, rootGlyph);
    }

    private int intervalTicks(OpRuntimeContext context, LoopRuntime runtime) {
        double loopSize = glyphSize(boundary);
        double childSize = glyphSize(runtime.child == null ? null : runtime.child.boundary());
        int maxInterval = maxIntervalTicks(loopSize, childSize);
        RandomSource random = context != null && context.level() != null
                ? context.level().getRandom() : RandomSource.create();
        return MIN_INTERVAL + random.nextInt(maxInterval - MIN_INTERVAL + 1);
    }

    static int maxIntervalTicks(double loopSize, double childSize) {
        double gap = loopSize <= 1.0E-9 || childSize <= 1.0E-9 ? 0.0
                : Math.clamp((loopSize - childSize) / loopSize, 0.0, 1.0);
        return (int) Math.clamp(Math.round(MAX_INTERVAL
                - (MAX_INTERVAL - MIN_INTERVAL) * gap), MIN_INTERVAL, MAX_INTERVAL);
    }

    private static double glyphSize(PositionedGlyph glyph) {
        if (glyph == null) return 0.0;
        return Math.sqrt(Math.max(0.0, glyph.length() * glyph.width()));
    }

    private static long gameTime(OpRuntimeContext context) {
        return context == null || context.level() == null ? 0L : context.level().getGameTime();
    }

    private static int concurrentCap(ArrayObject array, PersistentOp child) {
        return array == null ? 2 : concurrentCap(array.manaElements(), child);
    }

    static int concurrentCap(ManaElements available, PersistentOp child) {
        ManaElements cost = ArrayManaCost.collect(child);
        double ratio = Double.POSITIVE_INFINITY;
        for (ElementType type : ElementType.values()) {
            double required = cost.at(type);
            if (required <= 0.0) continue;
            ratio = Math.min(ratio, available.at(type) / required);
        }
        if (!Double.isFinite(ratio)) return 2;
        long n = (long) Math.floor(Math.max(0.0, ratio));
        if (n > Integer.MAX_VALUE / 2L) return Integer.MAX_VALUE;
        long cap = Math.max(1L, n * 2L);
        return (int) Math.clamp(cap, 1L, Integer.MAX_VALUE);
    }

    private static final class LoopRuntime {
        private final PersistentOp child;
        private final int cap;
        private final List<ActiveRun> runs = new ArrayList<>();
        private long nextFireTick;
        private long lastFullCheckTick = -FULL_CHECK_INTERVAL;

        private LoopRuntime(PersistentOp child, int cap) {
            this.child = child;
            this.cap = cap;
        }
    }

    private record ActiveRun(PersistentOp op, OpRuntimeContext context,
                             Map<String, Object> scratch, long startTick) {}
}
