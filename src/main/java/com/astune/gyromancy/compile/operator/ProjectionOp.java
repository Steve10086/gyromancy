package com.astune.gyromancy.compile.operator;

import com.astune.gyromancy.Gyromancy;
import com.astune.gyromancy.api.array.ArrayObject;
import com.astune.gyromancy.api.array.MagicArrayManager;
import com.astune.gyromancy.api.geometry.SurfaceFrame;
import com.astune.gyromancy.api.symbol.PositionedGlyph;
import com.astune.gyromancy.api.symbol.SymbolRole;
import com.astune.gyromancy.array.compile.CompileResult;
import com.astune.gyromancy.array.compile.OpDefinition;
import com.astune.gyromancy.array.compile.OpInput;
import com.astune.gyromancy.array.compile.OpInputMatcher;
import com.astune.gyromancy.array.compile.PositionCompiler;
import com.astune.gyromancy.array.compile.RegisteredOp;
import com.astune.gyromancy.array.runtime.ArrayEffectLifecycle;
import com.astune.gyromancy.array.runtime.OpRuntimeContext;
import com.astune.gyromancy.array.runtime.RuntimeHandle;
import com.astune.gyromancy.array.runtime.emit.EmitResult;
import com.astune.gyromancy.array.runtime.emit.EmittedObject;
import com.astune.gyromancy.canvas.CanvasDocument;
import com.astune.gyromancy.canvas.CanvasEntity;
import com.astune.gyromancy.canvas.CanvasGlyph;
import com.astune.gyromancy.compile.position.PositionOp;
import com.astune.gyromancy.compile.position.PositionOpDefinitions;
import com.astune.gyromancy.registry.ModAttachments;
import com.astune.gyromancy.symbol.SecretText;
import com.astune.gyromancy.symbol.SecretTextSymbol;
import com.astune.gyromancy.symbol.SymbolCatalog;
import com.astune.gyromancy.symbol.SymbolMana;
import com.astune.gyromancy.entity.projection.ProjectionCanvasEntity;
import com.astune.gyromancy.entity.projection.WandProjectionService;
import net.minecraft.resources.ResourceLocation;
import net.minecraft.server.level.ServerLevel;
import net.minecraft.world.phys.Vec3;

import java.util.ArrayList;
import java.util.Comparator;
import java.util.HashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Optional;
import java.util.Set;
import java.util.UUID;
import java.util.function.Function;
import java.util.stream.Collectors;

import static java.lang.Math.max;

/**
 * Projects the glyphs enclosed by a canvas outer circle onto a fixed parallel
 * plane. Placement structures authored inside the effect transform the base
 * emission into final placements; every resulting emission becomes one fixed
 * projection plane.
 */
@RegisteredOp
public final class ProjectionOp implements CompiledOp, PersistentOp {
    public static final ResourceLocation ID =
            ResourceLocation.fromNamespaceAndPath(Gyromancy.MODID, "projection");
    private static final List<OpInputMatcher> SOURCE_MATCHERS = List.of(
            OpInputMatcher.boundary(SymbolRole.OUTER_CIRCLE),
            OpInputMatcher.rawGroup(SymbolRole.OUTER_CIRCLE));
    private static final PositionCompiler POSITION_COMPILER =
            new PositionCompiler(PositionOpDefinitions.definitions());
    private static final String RUNTIME_KEY = "__projection_runtime";

    public static final OpDefinition DEFINITION = new OpDefinition() {
        @Override
        public ResourceLocation id() {
            return ID;
        }

        @Override
        public List<OpInputMatcher> match() {
            return List.of(OpInputMatcher.rune("star"), OpInputMatcher.rune("split"));
        }

        @Override
        public List<OpInputMatcher> accepted() {
            return List.of(OpInputMatcher.rune("arrow"), OpInputMatcher.rune("arrow_up"),
                    OpInputMatcher.secretText(), OpInputMatcher.op(PositionOp.class),
                    SOURCE_MATCHERS.getFirst(), SOURCE_MATCHERS.getLast());
        }

        @Override
        public CompileResult<CompiledOp> compile(PositionedGlyph boundary,
                                                  List<OpInput> matchedInputs,
                                                  List<OpInput> inputs) {
            if (!hasStaticSourceCircle(inputs)) {
                return new CompileResult.Failure<>(List.of(
                        new com.astune.gyromancy.array.compile.CompileDiagnostic(
                                "missing_projection_source",
                                "Projection requires a nested outer circle on a canvas")));
            }
            return new CompileResult.Success<>(new ProjectionOp(boundary, matchedInputs, inputs));
        }
    };

    private final PositionedGlyph boundary;
    private final List<OpInput> inputs;
    private final List<OpInput> matchedInputs;
    private final List<PositionOp> positionOps;
    private final int sourceIndex;
    private final float sizeOverride;
    private final boolean dynamicPlacement;

    private ProjectionOp(PositionedGlyph boundary, List<OpInput> matchedInputs,
                         List<OpInput> inputs) {
        this.boundary = boundary;
        this.matchedInputs = List.copyOf(matchedInputs);
        this.inputs = List.copyOf(inputs);
        ResolvedParts parts = resolveParts(this.inputs);
        this.positionOps = parts.positionOps();
        this.sourceIndex = parts.sourceIndex();
        this.sizeOverride = parts.sizeOverride();
        this.dynamicPlacement = hasDynamicPlacement(this.inputs);
    }

    /**
     * Position providers found inside the authored inputs. They are compile
     * metadata used to distinguish placement groups from the source circle;
     * runtime placement is consumed by the emit pipeline.
     */
    public List<PositionOp> positionOps() {
        return positionOps;
    }

    /** Decoded direct secret-text size override; {@code 0} keeps the document size. */
    public float sizeOverride() {
        return sizeOverride;
    }

    /** Whether a direct placement uses the live source normal for its initial orientation. */
    public boolean dynamicPlacement() {
        return dynamicPlacement;
    }

    @Override
    public ProjectionOp copyWithInputs(List<OpInput> inputs) {
        return new ProjectionOp(boundary, matchedInputs, inputs);
    }

    @Override
    public ResourceLocation id() {
        return ID;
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
    public int color() {
        return SymbolCatalog.glyphColorFor(ResourceLocation.fromNamespaceAndPath(
                Gyromancy.MODID, "star"));
    }

    @Override
    public RuntimeHandle activate(OpRuntimeContext context) {
        ServerLevel level = context.level();
        Optional<SourceCircle> sourceInput = resolveSourceCircle(context);
        if (sourceInput.isEmpty()) {
            Gyromancy.LOGGER.warn(
                    "[Projection] Root glyph #{} has no outer-circle source input",
                    boundary.glyphId());
            return new RuntimeHandle(Map.of());
        }
        Optional<SourceCircle> source = sourceInput.flatMap(circle -> resolveSource(level, circle));
        if (source.isEmpty()) {
            SourceCircle sourceCircle = sourceInput.get();
            String canvasDescription = sourceCircle.circle().sourceCanvasId()
                    .map(id -> {
                        var entity = level.getEntity(id);
                        return entity == null ? id + " (not loaded)"
                                : id + " (" + entity.getClass().getSimpleName() + ")";
                    })
                    .orElse("missing source canvas id");
            Gyromancy.LOGGER.warn(
                    "[Projection] Source outer circle #{} has no live source canvas: {}",
                    sourceCircle.circle().glyphId(), canvasDescription);
            return new RuntimeHandle(Map.of());
        }

        SourceCircle sourceCircle = source.get();
        MagicArrayManager manager = level.getData(ModAttachments.ARRAY_MANAGER);
        CanvasDocument sourceDocument = sourceCircle.canvas().document();
        CanvasGlyph sourceGlyph = sourceDocument.glyphs().stream()
                .filter(glyph -> glyph.glyphUuid().equals(sourceCircle.circle().glyphUuid()))
                .findFirst().orElse(null);
        // The authored document is authoritative. Live glyph bounds may be
        // stale or expressed in a different source plane after a refresh.
        Set<UUID> selected = sourceGlyph == null
                ? manager.getGlyphsForCanvas(sourceCircle.canvas().getUUID()).stream()
                        .filter(glyph -> !glyph.glyphUuid().equals(sourceCircle.circle().glyphUuid()))
                        .filter(glyph -> inside(sourceCircle.circle(), glyph))
                        .map(PositionedGlyph::glyphUuid)
                        .collect(Collectors.toSet())
                : sourceDocument.glyphs().stream()
                        .filter(glyph -> !glyph.glyphUuid().equals(sourceGlyph.glyphUuid()))
                        .filter(glyph -> insideDocument(sourceGlyph, glyph))
                        .map(CanvasGlyph::glyphUuid)
                        .collect(Collectors.toSet());
        if (selected.isEmpty()) {
            Gyromancy.LOGGER.warn(
                    "[Projection] Source outer circle #{} contains no glyphs on canvas {}",
                    sourceCircle.circle().glyphId(), sourceCircle.canvas().getId());
            return new RuntimeHandle(Map.of());
        }

        int manaId = SymbolMana.dominantId(sourceDocument.strokeEffects(),
                sourceDocument.glyphs().stream()
                        .filter(glyph -> selected.contains(glyph.glyphUuid()))
                        .map(CanvasGlyph::cells)
                        .toList());
        SurfaceFrame sourceFrame = sourceCircle.canvas().surfaceFrame();

        List<EmitOp.Emission> emissions = emissions(context,
                sourceFrame.origin().add(projectionOffset(context)));
        if (emissions.isEmpty()) {
            Gyromancy.LOGGER.warn(
                    "[Projection] Root glyph #{} produced no placement emissions",
                    boundary.glyphId());
            return new RuntimeHandle(Map.of());
        }

        UUID arrayId = context.array() == null ? null : context.array().arrayId();
        UUID projectionSourceGlyphId = projectionRootGlyphId(
                sourceDocument, selected, sourceCircle.circle());
        ProjectionRuntimeState state = new ProjectionRuntimeState(
                emissions, sourceDocument, selected, sourceCircle, sourceFrame, manaId,
                projectionSourceGlyphId);
        EmitResult result = emitBatch(level, context, state, arrayId, state.batchSize);
        Map<String, Object> scratch = new HashMap<>(result.toRuntimeHandle().scratchData());
        scratch.put(RUNTIME_KEY, state);
        return new RuntimeHandle(Map.copyOf(scratch));
    }

    @Override
    public void tick(OpRuntimeContext context, Map<String, Object> scratchData) {
        ProjectionRuntimeState state = runtime(scratchData);
        if (state == null || !state.hasPending() || context == null) return;
        if (!(context.level() instanceof ServerLevel level)) return;
        UUID arrayId = context.array() == null ? null : context.array().arrayId();
        EmitResult result = emitBatch(level, context, state, arrayId, state.batchSize);
        if (arrayId != null) {
            ArrayEffectLifecycle.bindEmittedEntities(
                    level, arrayId, result.toRuntimeHandle().scratchData());
        }
    }

    @Override
    public boolean isAlive(OpRuntimeContext context, Map<String, Object> scratchData) {
        ProjectionRuntimeState state = runtime(scratchData);
        if (state != null) {
            if (state.hasPending()) return true;
            for (ArrayObject.EntityRef ref : state.emitted) {
                if (context != null && context.level() != null
                        && ref.resolve(context.level()) instanceof net.minecraft.world.entity.Entity entity
                        && entity.isAlive()) {
                    return true;
                }
            }
            return false;
        }
        return false;
    }

    private EmitResult emitBatch(ServerLevel level, OpRuntimeContext context,
                                 ProjectionRuntimeState state, UUID arrayId, int requested) {
        EmitResult result = new EmitResult();
        int end = Math.min(state.nextIndex + Math.max(1, requested), state.emissions.size());
        for (int index = state.nextIndex; index < end; index++) {
            EmitOp.Emission emission = state.emissions.get(index);
            Vec3 normal = dynamicPlacement
                    ? dynamicPlacementNormal(context) : emission.velocity();
            if (normal.lengthSqr() < 1.0E-8) normal = state.sourceFrame.normal();
            normal = normal.normalize();
            CanvasDocument document = WandProjectionService.copySelectedGlyphsForProjection(
                    state.sourceDocument, state.selected,
                    state.projectionSourceGlyphId, state.manaId);
            SurfaceFrame targetFrame = SurfaceFrame.facing(
                    emission.position(), normal, new Vec3(0.0, 1.0, 0.0));
            ProjectionCanvasEntity projection = ProjectionCanvasEntity.createFixed(
                    level, targetFrame, document);
            if (sizeOverride > 0.0F) {
                projection.setProjectionSize(sizeOverride);
            } else {
                projection.setProjectionSize(
                        (float) Math.max(1.0, state.sourceCircle.canvas().worldWidth()));
            }
            List<EntityPayload> payloads = emission.payloads();
            if (!payloads.isEmpty()) projection.setPayload(payloads);
            if (arrayId != null) projection.bindPayloadToArray(arrayId);
            if (!level.addFreshEntity(projection)) {
                Gyromancy.LOGGER.warn(
                        "[Projection] Failed to add projection for root glyph #{}",
                        boundary.glyphId());
                continue;
            }
            logProjectionPlacement(level, projection, state.sourceCircle.circle(),
                    state.sourceFrame, state.sourceDocument, arrayId, index,
                    state.emissions.size(), normal);
            projection.broadcastSnapshot();
            state.emitted.add(ArrayObject.EntityRef.of(projection));
            result.add(new EmittedObject(ID, ArrayObject.EntityRef.of(projection)));
        }
        state.nextIndex = end;
        return result;
    }

    private static void logProjectionPlacement(ServerLevel level,
                                                ProjectionCanvasEntity projection,
                                                PositionedGlyph sourceCircle,
                                                SurfaceFrame sourceFrame,
                                                CanvasDocument document,
                                                UUID sourceArrayId, int index, int total,
                                                Vec3 normal) {
        Vec3 projectionPos = projection.position();
        Gyromancy.LOGGER.debug(
                "[ProjectionPos] projection id={} uuid={} pos={} normal={} sourceArray={} emission={}/{}",
                projection.getId(), projection.getUUID(), ArrayPositionDebug.vec(projectionPos),
                ArrayPositionDebug.vec(normal), sourceArrayId, index + 1, total);
        Gyromancy.LOGGER.debug(
                "[ProjectionPos]   document={}x{} physical={}x{} projectionSize={} worldWidth={} worldHeight={}",
                document.resolutionWidth(), document.resolutionHeight(),
                document.physicalWidth(), document.physicalHeight(),
                projection.projectionSize(), projection.worldWidth(), projection.worldHeight());
        Gyromancy.LOGGER.debug(
                "[ProjectionPos]   sourceCircle={} center={} length={} width={} sourceFrame={}",
                sourceCircle.glyphId(), ArrayPositionDebug.vec(sourceCircle.center()),
                sourceCircle.length(), sourceCircle.width(),
                ArrayPositionDebug.frame(sourceFrame));
        ArrayObject sourceArray = ArrayPositionDebug.array(level, sourceArrayId);
        Gyromancy.LOGGER.debug(
                "[ProjectionPos]   firstOrderArray={} projectionToFirstOrder={} playerToProjection={}",
                ArrayPositionDebug.array(sourceArray),
                sourceArray == null ? "none"
                        : projectionPos.distanceTo(sourceArray.rootCircleGlyph().center()),
                ArrayPositionDebug.playerDistance(level, projectionPos));
        MagicArrayManager manager = level.getData(ModAttachments.ARRAY_MANAGER);
        List<ArrayObject> arrays = manager.getArrayObjsForCanvas(projection.getUUID());
        if (arrays.isEmpty()) {
            Gyromancy.LOGGER.debug(
                    "[ProjectionPos]   no secondary array registered for projection uuid={}",
                    projection.getUUID());
            return;
        }
        for (ArrayObject array : arrays) {
            PositionedGlyph root = array.rootCircleGlyph();
            Vec3 offset = root.center().subtract(projectionPos);
            SurfaceFrame frame = projection.surfaceFrame();
            double localU = offset.dot(frame.axisU());
            double localV = offset.dot(frame.axisV());
            double normalizedU = 0.5 + localU / Math.max(1.0E-6, projection.worldWidth());
            double normalizedV = 0.5 - localV / Math.max(1.0E-6, projection.worldHeight());
            Gyromancy.LOGGER.debug(
                    "[ProjectionPos]   secondaryArray={} root={} rootCenter={} rootOffset={} localUV=({}, {}) normalizedUV=({}, {}) bound={}",
                    array.arrayId(), root.glyphId(), ArrayPositionDebug.vec(root.center()),
                    ArrayPositionDebug.vec(offset),
                    String.format(Locale.ROOT, "%.4f", localU),
                    String.format(Locale.ROOT, "%.4f", localV),
                    String.format(Locale.ROOT, "%.4f", normalizedU),
                    String.format(Locale.ROOT, "%.4f", normalizedV),
                    array.boundGlyphs().size());
            Gyromancy.LOGGER.debug(
                    "[ProjectionPos]   secondaryRootFrame={}",
                    ArrayPositionDebug.frame(root.surface()));
        }
    }

    /**
     * Applies the effect's own emit operators (arrows and placement
     * structures) to one base projection emission, exactly like
     * {@link EntityEffectOp#emissions}.
     */
    private List<EmitOp.Emission> emissions(OpRuntimeContext context, Vec3 basePosition) {
        OpRuntimeContext emissionContext = context == null
                ? OpRuntimeContext.empty().withEmissionOrigin(basePosition)
                : context.withEmissionOrigin(basePosition);
        List<EmitOp.Emission> resolved = List.of(new EmitOp.Emission(
                basePosition, sourceNormal(context), 0.0, 1.0F, false));
        for (OpInput input : inputs) {
            if (!(input instanceof OpInput.Op op)
                    || !(op.operator() instanceof EmitOp emitOp)) continue;
            List<EmitOp.Emission> transformed = new ArrayList<>();
            for (EmitOp.Emission emission : resolved) {
                transformed.addAll(emitOp.transformEmissions(
                        List.of(emission),
                        emissionContext.withEmissionOrigin(emission.position())));
            }
            resolved = List.copyOf(transformed);
        }
        return resolved;
    }

    private Vec3 sourceNormal(OpRuntimeContext context) {
        PositionedGlyph liveBoundary = context.liveGlyph(boundary);
        Vec3 normal = liveBoundary.surface().normal();
        return normal.lengthSqr() < 1.0E-8 ? Vec3.ZERO : normal.normalize();
    }

    private Vec3 dynamicPlacementNormal(OpRuntimeContext context) {
        if (context == null) return boundary.surface().normal();
        SurfaceFrame frame = context.frameFor(boundary);
        return frame == null ? sourceNormal(context) : frame.normal();
    }

    private static boolean hasDynamicPlacement(List<OpInput> inputs) {
        return inputs.stream()
                .filter(OpInput.Op.class::isInstance)
                .map(OpInput.Op.class::cast)
                .map(OpInput.Op::operator)
                .anyMatch(op -> op instanceof PlacementEmitOp placement
                        && placement.dynamic());
    }

    @Override
    public void deactivate(OpRuntimeContext context, Map<String, Object> scratchData) {
        ProjectionRuntimeState state = runtime(scratchData);
        if (state != null) {
            for (ArrayObject.EntityRef ref : state.emitted) {
                if (context == null || context.level() == null) continue;
                net.minecraft.world.entity.Entity entity = ref.resolve(context.level());
                if (entity != null) entity.discard();
            }
            state.emitted.clear();
            state.nextIndex = state.emissions.size();
        }
        if (context != null && context.level() != null) {
            EmitResult.discardEmittedEntities(context.level(), scratchData);
        }
    }

    private static ProjectionRuntimeState runtime(Map<String, Object> scratchData) {
        Object value = scratchData == null ? null : scratchData.get(RUNTIME_KEY);
        return value instanceof ProjectionRuntimeState state ? state : null;
    }

    static int batchSize(int total) {
        return total <= 0 ? 0 : Math.max(1, (int) Math.ceil(total * 0.1));
    }

    private static final class ProjectionRuntimeState {
        private final List<EmitOp.Emission> emissions;
        private final CanvasDocument sourceDocument;
        private final Set<UUID> selected;
        private final SourceCircle sourceCircle;
        private final SurfaceFrame sourceFrame;
        private final int manaId;
        private final UUID projectionSourceGlyphId;
        private final int batchSize;
        private final List<ArrayObject.EntityRef> emitted = new ArrayList<>();
        private int nextIndex;

        private ProjectionRuntimeState(List<EmitOp.Emission> emissions,
                                       CanvasDocument sourceDocument, Set<UUID> selected,
                                       SourceCircle sourceCircle, SurfaceFrame sourceFrame,
                                       int manaId, UUID projectionSourceGlyphId) {
            this.emissions = List.copyOf(emissions);
            this.sourceDocument = sourceDocument;
            this.selected = Set.copyOf(selected);
            this.sourceCircle = sourceCircle;
            this.sourceFrame = sourceFrame;
            this.manaId = manaId;
            this.projectionSourceGlyphId = projectionSourceGlyphId;
            this.batchSize = batchSize(emissions.size());
        }

        private boolean hasPending() {
            return nextIndex < emissions.size();
        }
    }

    private Vec3 projectionOffset(OpRuntimeContext context) {
        PositionedGlyph liveBoundary = context.liveGlyph(boundary);
        Vec3 normal = liveBoundary.surface().normal();
        Vec3 base = normal.normalize().scale(2.0 - (double) 1 / 16);
        return arrowOffset(glyph -> context.liveGlyph(glyph), normal, base);
    }

    /** Adds the arrow overlay (and its lift correction) on top of a base offset. */
    private Vec3 arrowOffset(Function<PositionedGlyph, PositionedGlyph> liveGlyph,
                             Vec3 normal, Vec3 base) {
        Vec3 offset = base;
        double arrowSizeSum = 0.0;
        for (OpInput input : inputs) {
            if (!(input instanceof OpInput.Rune rune)) continue;
            PositionedGlyph glyph = liveGlyph.apply(rune.glyph());
            double size = glyph.length();
            switch (rune.symbolName()) {
                case "arrow" -> {
                    arrowSizeSum += size;
                    if (glyph.front().lengthSqr() >= 1.0E-8) {
                        offset = offset.add(glyph.front().normalize().scale(size));
                    }
                }
                case "arrow_up" -> {
                    arrowSizeSum += size;
                    offset = offset.add(normal.scale(size));
                }
                default -> {
                }
            }
        }
        double speed = max(0, offset.length() - 2);
        return offset.add(normal.scale((arrowSizeSum - speed) + 0.2 * speed));
    }

    private static ResolvedParts resolveParts(List<OpInput> inputs) {
        List<PositionOp> positions = new ArrayList<>();
        List<SecretText> sizeBits = new ArrayList<>();
        int sourceIndex = -1;
        for (int index = 0; index < inputs.size(); index++) {
            OpInput input = inputs.get(index);
            if (input instanceof OpInput.Rune rune) {
                SecretTextSymbol secret = SecretTextSymbol.fromId(rune.glyph().symbolId());
                if (secret != null) sizeBits.add(secret.type());
                continue;
            }
            boolean provided = false;
            for (PositionOp position : positionOpsOf(input)) {
                if (positions.contains(position)) continue;
                positions.add(position);
                provided = true;
            }
            if (provided) continue;
            if (sourceIndex < 0 && isOuterCircleInput(input)) sourceIndex = index;
        }
        float size = sizeBits.isEmpty() ? 0.0F : ShapeOp.decodeBinary(sizeBits);
        return new ResolvedParts(List.copyOf(positions), sourceIndex, size);
    }

    /**
     * Lenient position classification: a direct PositionOp, a placement
     * structure carrying compiled PositionOp children, or a group that
     * compiles into a PositionOp provides poses; anything else stays a
     * source-circle candidate.
     */
    private static List<PositionOp> positionOpsOf(OpInput input) {
        if (input instanceof OpInput.Op op) {
            if (op.operator() instanceof PositionOp position) return List.of(position);
            List<PositionOp> nested = new ArrayList<>();
            for (OpInput child : op.operator().inputs()) {
                if (child instanceof OpInput.Op childOp
                        && childOp.operator() instanceof PositionOp position) {
                    nested.add(position);
                }
            }
            return List.copyOf(nested);
        }
        if (!(input instanceof OpInput.RawGroup raw)) return List.of();
        try {
            CompileResult<CompiledOp> compiled = POSITION_COMPILER.compile(raw);
            if (compiled instanceof CompileResult.Success<CompiledOp> success
                    && success.value() instanceof PositionOp position) {
                return List.of(position);
            }
        } catch (RuntimeException exception) {
            Gyromancy.LOGGER.debug("[Projection] Rejected position group: {}",
                    exception.getMessage());
        }
        return List.of();
    }

    private static boolean isOuterCircleInput(OpInput input) {
        return switch (input) {
            case OpInput.RawGroup raw -> raw.boundary() != null
                    && raw.boundary().role() == SymbolRole.OUTER_CIRCLE;
            case OpInput.Op op -> {
                boolean fromSourceGroup = op.sourceGroup() != null
                        && op.sourceGroup().boundary() != null
                        && op.sourceGroup().boundary().role() == SymbolRole.OUTER_CIRCLE;
                PositionedGlyph circle = op.operator().boundary();
                yield fromSourceGroup
                        || circle != null && circle.role() == SymbolRole.OUTER_CIRCLE;
            }
            case OpInput.Rune ignored -> false;
        };
    }

    private record ResolvedParts(List<PositionOp> positionOps, int sourceIndex,
                                 float sizeOverride) {}

    private static boolean inside(PositionedGlyph outer, PositionedGlyph glyph) {
        SurfaceFrame.SurfaceBounds bounds = glyph.boundsOn(outer.surface());
        if (glyph.role() == SymbolRole.OUTER_CIRCLE) {
            return bounds.minU() >= outer.minWorldX()
                    && bounds.maxU() <= outer.maxWorldX()
                    && bounds.minV() >= outer.minWorldY()
                    && bounds.maxV() <= outer.maxWorldY();
        }
        double u = bounds.centerU();
        double v = bounds.centerV();
        return u >= outer.minWorldX() && u <= outer.maxWorldX()
                && v >= outer.minWorldY() && v <= outer.maxWorldY();
    }

    /** Document-space containment used for projection selection. */
    private static boolean insideDocument(CanvasGlyph outer, CanvasGlyph glyph) {
        if (glyph.role() == SymbolRole.OUTER_CIRCLE) {
            return containsDocument(outer, glyph);
        }
        double u = (glyph.minX() + glyph.maxX()) * 0.5;
        double v = (glyph.minY() + glyph.maxY()) * 0.5;
        return u >= outer.minX() && u <= outer.maxX()
                && v >= outer.minY() && v <= outer.maxY();
    }

    private static boolean containsDocument(CanvasGlyph outer, CanvasGlyph glyph) {
        return glyph.minX() >= outer.minX() && glyph.maxX() <= outer.maxX()
                && glyph.minY() >= outer.minY() && glyph.maxY() <= outer.maxY();
    }

    /**
     * Chooses the authored circle that becomes the secondary array root. The
     * raw projection source may be a wrapper circle; the projected canvas must
     * be anchored to the actual root of the selected structure.
     */
    static UUID projectionRootGlyphId(CanvasDocument document, Set<UUID> selected,
                                      PositionedGlyph fallback) {
        List<CanvasGlyph> circles = document.glyphs().stream()
                .filter(glyph -> selected.contains(glyph.glyphUuid()))
                .filter(glyph -> glyph.role() == SymbolRole.OUTER_CIRCLE)
                .toList();
        if (circles.isEmpty()) return fallback.glyphUuid();

        List<CanvasGlyph> topLevel = circles.stream()
                .filter(circle -> circles.stream().noneMatch(other ->
                        !other.glyphUuid().equals(circle.glyphUuid())
                                && containsDocument(other, circle)))
                .toList();
        List<CanvasGlyph> candidates = topLevel.isEmpty() ? circles : topLevel;
        return candidates.stream()
                .max(Comparator.comparingDouble(circle ->
                        (circle.maxX() - circle.minX()) * (circle.maxY() - circle.minY())))
                .map(CanvasGlyph::glyphUuid)
                .orElse(fallback.glyphUuid());
    }

    private static boolean hasStaticSourceCircle(List<OpInput> inputs) {
        return resolveParts(inputs).sourceIndex() >= 0;
    }

    private Optional<SourceCircle> resolveSourceCircle(OpRuntimeContext context) {
        if (sourceIndex < 0 || sourceIndex >= inputs.size()) return Optional.empty();
        OpInput input = inputs.get(sourceIndex);
        if (input instanceof OpInput.RawGroup raw) {
            return Optional.of(new SourceCircle(context.liveGlyph(raw.boundary()), null));
        }
        if (input instanceof OpInput.Op op) {
            PositionedGlyph circle = op.sourceGroup() != null
                    && op.sourceGroup().boundary() != null
                    ? op.sourceGroup().boundary() : op.operator().boundary();
            if (circle == null || circle.role() != SymbolRole.OUTER_CIRCLE) {
                return Optional.empty();
            }
            return Optional.of(new SourceCircle(context.liveGlyph(circle), null));
        }
        return Optional.empty();
    }

    private static Optional<SourceCircle> resolveSource(ServerLevel level, SourceCircle source) {
        return source.circle().sourceCanvasId()
                .flatMap(id -> level.getEntity(id) instanceof CanvasEntity canvas
                        ? Optional.of(new SourceCircle(source.circle(), canvas))
                        : Optional.empty());
    }

    private record SourceCircle(PositionedGlyph circle, CanvasEntity canvas) {}
}
