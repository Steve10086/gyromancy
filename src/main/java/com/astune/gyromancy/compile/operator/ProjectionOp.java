package com.astune.gyromancy.compile.operator;

import com.astune.gyromancy.Gyromancy;
import com.astune.gyromancy.api.array.ArrayObject;
import com.astune.gyromancy.api.array.MagicArrayManager;
import com.astune.gyromancy.api.geometry.SurfaceFrame;
import com.astune.gyromancy.api.symbol.PositionedGlyph;
import com.astune.gyromancy.api.symbol.SymbolRole;
import com.astune.gyromancy.array.compile.CompileDiagnostic;
import com.astune.gyromancy.array.compile.CompileResult;
import com.astune.gyromancy.array.compile.OpDefinition;
import com.astune.gyromancy.array.compile.opfactory.FactoryOpDefinition;
import com.astune.gyromancy.array.compile.opfactory.OpFactoryArgument;
import com.astune.gyromancy.array.compile.opfactory.OpFactoryArguments;
import com.astune.gyromancy.array.compile.OpInput;
import com.astune.gyromancy.array.compile.RegisteredOp;
import com.astune.gyromancy.array.runtime.ArrayEffectLifecycle;
import com.astune.gyromancy.array.runtime.OpRuntimeContext;
import com.astune.gyromancy.array.runtime.RuntimeHandle;
import com.astune.gyromancy.array.runtime.emit.EmitResult;
import com.astune.gyromancy.array.runtime.emit.EmittedObject;
import com.astune.gyromancy.canvas.CanvasDocument;
import com.astune.gyromancy.canvas.CanvasEntity;
import com.astune.gyromancy.canvas.CanvasGlyph;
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
    private static final String RUNTIME_KEY = "__projection_runtime";

    public static final OpDefinition DEFINITION = FactoryOpDefinition.create(ID,
            (context, boundary, matchedInputs, inputs, arguments) ->
                    create(boundary, matchedInputs, inputs, arguments));

    private final PositionedGlyph boundary;
    private final List<OpInput> inputs;
    private final List<OpInput> matchedInputs;
    private final OpInput.RawGroup source;
    private final OpInput.Op emit;
    private final List<OpInput.Rune> arrows;
    private final int sourceIndex;
    private final int emitIndex;
    private final float sizeOverride;
    private final boolean dynamicPlacement;

    private ProjectionOp(PositionedGlyph boundary, List<OpInput> matchedInputs,
                         List<OpInput> inputs, OpInput.RawGroup source, OpInput.Op emit,
                         List<OpInput.Rune> arrows, int sourceIndex, int emitIndex,
                         float sizeOverride, boolean dynamicPlacement) {
        this.boundary = boundary;
        this.matchedInputs = List.copyOf(matchedInputs);
        this.inputs = List.copyOf(inputs);
        this.source = source;
        this.emit = emit;
        this.arrows = List.copyOf(arrows);
        this.sourceIndex = sourceIndex;
        this.emitIndex = emitIndex;
        this.sizeOverride = sizeOverride;
        this.dynamicPlacement = dynamicPlacement;
    }

    private static CompileResult<CompiledOp> create(PositionedGlyph boundary,
                                                    List<OpInput> matchedInputs,
                                                    List<OpInput> inputs,
                                                    OpFactoryArguments arguments) {
        OpFactoryArgument sourceArgument = arguments.first("source").orElse(null);
        if (sourceArgument == null
                || !(sourceArgument.originalInput() instanceof OpInput.RawGroup source)) {
            return failure("missing_projection_source",
                    "Projection requires one raw outer-circle source");
        }
        OpFactoryArgument emitArgument = arguments.first("emit").orElse(null);
        OpInput.Op emit = null;
        if (emitArgument != null) {
            if (!(emitArgument.originalInput() instanceof OpInput.Op op)
                    || !(op.operator() instanceof EmitOp)) {
                return failure("invalid_projection_emit",
                        "Projection emit must be a compiled EmitOp");
            }
            emit = op;
        }
        int sourceIndex = indexOfIdentity(inputs, sourceArgument.originalInput());
        int emitIndex = emit == null ? -1 : indexOfIdentity(inputs, emitArgument.originalInput());
        if (sourceIndex < 0 || emit != null && emitIndex < 0) {
            return failure("invalid_projection_binding",
                    "Projection source or emit is missing from the direct inputs");
        }
        List<OpInput.Rune> arrows = new ArrayList<>();
        for (String name : List.of("arrow", "arrow_up")) {
            for (OpFactoryArgument argument : arguments.all(name)) {
                if (argument.originalInput() instanceof OpInput.Rune rune) arrows.add(rune);
            }
        }
        return new CompileResult.Success<>(new ProjectionOp(
                boundary, matchedInputs, inputs, source, emit, arrows,
                sourceIndex, emitIndex, sizeOverride(arguments),
                hasDynamicPlacement(emit)));
    }

    /** Decoded direct secret-text size override; {@code 0} keeps the document size. */
    public float sizeOverride() {
        return sizeOverride;
    }

    /** Whether the bound placement uses the live source normal for its initial orientation. */
    public boolean dynamicPlacement() {
        return dynamicPlacement;
    }

    @Override
    public ProjectionOp copyWithInputs(List<OpInput> inputs) {
        if (sourceIndex < 0 || sourceIndex >= inputs.size()
                || !(inputs.get(sourceIndex) instanceof OpInput.RawGroup source)) {
            throw new IllegalStateException("Projection source binding moved");
        }
        OpInput.Op emit = null;
        if (emitIndex >= 0) {
            if (emitIndex >= inputs.size()
                    || !(inputs.get(emitIndex) instanceof OpInput.Op op)
                    || !(op.operator() instanceof EmitOp)) {
                throw new IllegalStateException("Projection emit binding moved");
            }
            emit = op;
        }
        return new ProjectionOp(boundary, matchedInputs, inputs, source, emit, arrows,
                sourceIndex, emitIndex, sizeOverride, hasDynamicPlacement(emit));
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
        SourceCircle sourceInput = new SourceCircle(
                context.liveGlyph(source.boundary()), null);
        Optional<SourceCircle> source = resolveSource(level, sourceInput);
        if (source.isEmpty()) {
            SourceCircle sourceCircle = sourceInput;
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
            projection.broadcastSnapshot();
            state.emitted.add(ArrayObject.EntityRef.of(projection));
            result.add(new EmittedObject(ID, ArrayObject.EntityRef.of(projection)));
        }
        state.nextIndex = end;
        return result;
    }

    /**
     * Applies the bound emit operator to one base projection emission, exactly
     * like {@link EntityEffectOp#emissions}.
     */
    private List<EmitOp.Emission> emissions(OpRuntimeContext context, Vec3 basePosition) {
        OpRuntimeContext emissionContext = context == null
                ? OpRuntimeContext.empty().withEmissionOrigin(basePosition)
                : context.withEmissionOrigin(basePosition);
        List<EmitOp.Emission> resolved = List.of(new EmitOp.Emission(
                basePosition, sourceNormal(context), 0.0, 1.0F, false));
        if (emit == null) return resolved;

        EmitOp emitOp = (EmitOp) emit.operator();
        List<EmitOp.Emission> transformed = new ArrayList<>();
        for (EmitOp.Emission emission : resolved) {
            transformed.addAll(emitOp.transformEmissions(
                    List.of(emission),
                    emissionContext.withEmissionOrigin(emission.position())));
        }
        return List.copyOf(transformed);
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

    private static boolean hasDynamicPlacement(OpInput.Op emit) {
        return emit != null
                && emit.operator() instanceof PlacementEmitOp placement
                && placement.dynamic();
    }

    private static float sizeOverride(OpFactoryArguments arguments) {
        List<SecretText> sizeBits = new ArrayList<>();
        for (OpFactoryArgument argument : arguments.all("secret")) {
            if (!(argument.originalInput() instanceof OpInput.Rune rune)) continue;
            SecretTextSymbol secret = SecretTextSymbol.fromId(rune.glyph().symbolId());
            if (secret != null) sizeBits.add(secret.type());
        }
        return sizeBits.isEmpty() ? 0.0F : ShapeOp.sizeForBits(sizeBits);
    }

    private static int indexOfIdentity(List<OpInput> inputs, OpInput target) {
        for (int index = 0; index < inputs.size(); index++) {
            if (inputs.get(index) == target) return index;
        }
        return -1;
    }

    private static CompileResult<CompiledOp> failure(String code, String message) {
        return new CompileResult.Failure<>(List.of(new CompileDiagnostic(code, message)));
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
        for (OpInput.Rune rune : arrows) {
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

    private static Optional<SourceCircle> resolveSource(ServerLevel level, SourceCircle source) {
        return source.circle().sourceCanvasId()
                .flatMap(id -> level.getEntity(id) instanceof CanvasEntity canvas
                        ? Optional.of(new SourceCircle(source.circle(), canvas))
                        : Optional.empty());
    }

    private record SourceCircle(PositionedGlyph circle, CanvasEntity canvas) {}
}
