package com.astune.gyromancy.compile.operator;

import com.astune.gyromancy.Gyromancy;
import com.astune.gyromancy.api.array.ArrayObject;
import com.astune.gyromancy.api.array.MagicArrayManager;
import com.astune.gyromancy.api.effect.MagicEffect;
import com.astune.gyromancy.api.geometry.SurfaceFrame;
import com.astune.gyromancy.api.symbol.PositionedGlyph;
import com.astune.gyromancy.api.symbol.SymbolRole;
import com.astune.gyromancy.array.compile.CompileResult;
import com.astune.gyromancy.array.compile.OpDefinition;
import com.astune.gyromancy.array.compile.OpInput;
import com.astune.gyromancy.array.compile.OpInputMatcher;
import com.astune.gyromancy.array.compile.PositionCompiler;
import com.astune.gyromancy.array.compile.RegisteredOp;
import com.astune.gyromancy.array.runtime.OpRuntimeContext;
import com.astune.gyromancy.array.runtime.RuntimeHandle;
import com.astune.gyromancy.array.runtime.emit.EmitResult;
import com.astune.gyromancy.array.runtime.emit.EmittedObject;
import com.astune.gyromancy.canvas.CanvasDocument;
import com.astune.gyromancy.canvas.CanvasEntity;
import com.astune.gyromancy.canvas.CanvasGlyph;
import com.astune.gyromancy.compile.position.PositionContext;
import com.astune.gyromancy.compile.position.PositionOp;
import com.astune.gyromancy.compile.position.PositionOpDefinitions;
import com.astune.gyromancy.compile.position.PositionValue;
import com.astune.gyromancy.registry.ModAttachments;
import com.astune.gyromancy.symbol.SecretText;
import com.astune.gyromancy.symbol.SecretTextSymbol;
import com.astune.gyromancy.symbol.SymbolCatalog;
import com.astune.gyromancy.symbol.SymbolMana;
import com.astune.gyromancy.entity.projection.ProjectionCanvasEntity;
import com.astune.gyromancy.entity.projection.WandProjectionService;
import net.minecraft.resources.ResourceLocation;
import net.minecraft.server.level.ServerLevel;
import net.minecraft.util.RandomSource;
import net.minecraft.world.phys.Vec3;

import java.util.ArrayList;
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
 * plane. Nested position groups turn this into a stable multi-projection
 * source: one plane per valid slot, driven per tick by a pose payload.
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

    private ProjectionOp(PositionedGlyph boundary, List<OpInput> matchedInputs,
                         List<OpInput> inputs) {
        this.boundary = boundary;
        this.matchedInputs = List.copyOf(matchedInputs);
        this.inputs = List.copyOf(inputs);
        ResolvedParts parts = resolveParts(this.inputs);
        this.positionOps = parts.positionOps();
        this.sourceIndex = parts.sourceIndex();
        this.sizeOverride = parts.sizeOverride();
    }

    /** Compiled position providers; empty keeps the legacy single-projection path. */
    public List<PositionOp> positionOps() {
        return positionOps;
    }

    /** Decoded direct secret-text size override; {@code 0} keeps the document size. */
    public float sizeOverride() {
        return sizeOverride;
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
        Set<UUID> selected = manager.getGlyphsForCanvas(sourceCircle.canvas().getUUID()).stream()
                .filter(glyph -> !glyph.glyphUuid().equals(sourceCircle.circle().glyphUuid()))
                .filter(glyph -> inside(sourceCircle.circle(), glyph))
                .map(PositionedGlyph::glyphUuid)
                .collect(Collectors.toSet());
        if (selected.isEmpty()) {
            Gyromancy.LOGGER.warn(
                    "[Projection] Source outer circle #{} contains no glyphs on canvas {}",
                    sourceCircle.circle().glyphId(), sourceCircle.canvas().getId());
            return new RuntimeHandle(Map.of());
        }

        CanvasDocument sourceDocument = sourceCircle.canvas().document();
        int manaId = SymbolMana.dominantId(sourceDocument.strokeEffects(),
                sourceDocument.glyphs().stream()
                        .filter(glyph -> selected.contains(glyph.glyphUuid()))
                        .map(CanvasGlyph::cells)
                        .toList());
        SurfaceFrame sourceFrame = sourceCircle.canvas().surfaceFrame();

        if (positionOps.isEmpty()) {
            CanvasDocument document = WandProjectionService.copySelectedGlyphsForProjection(
                    sourceDocument, selected, sourceCircle.circle(), sourceFrame, manaId);
            Vec3 offset = projectionOffset(context);
            SurfaceFrame targetFrame = new SurfaceFrame(
                    sourceFrame.origin().add(offset),
                    sourceFrame.axisU(), sourceFrame.axisV(), sourceFrame.normal());
            ProjectionCanvasEntity projection = ProjectionCanvasEntity.createFixed(
                    level, targetFrame, document);
            EmitResult result = new EmitResult();
            if (!level.addFreshEntity(projection)) {
                Gyromancy.LOGGER.warn(
                        "[Projection] Failed to add fixed projection for root glyph #{}",
                        boundary.glyphId());
                return new RuntimeHandle(Map.of());
            }
            // The entity can be added from inside another canvas' onAdded callback,
            // before the tracker emits StartTracking. Mirror the wand placement
            // path so an already tracking client receives the raster immediately.
            projection.broadcastSnapshot();
            result.add(new EmittedObject(ID, ArrayObject.EntityRef.of(projection)));
            return result.toRuntimeHandle();
        }

        ArrayObject array = context.array();
        if (array == null) {
            Gyromancy.LOGGER.warn(
                    "[Projection] Position-driven projection for root glyph #{} has no bound array",
                    boundary.glyphId());
            return new RuntimeHandle(Map.of());
        }
        PositionContext initial = positionContext(context);
        List<ProjectionCanvasEntity> projections = new ArrayList<>();
        for (int positionIndex = 0; positionIndex < positionOps.size(); positionIndex++) {
            PositionOp.PoseSampler sampler = positionOps.get(positionIndex).openSampler(initial);
            for (int slot = 0; slot < sampler.slotCount(); slot++) {
                Optional<PositionValue> pose = sampler.pose(slot, initial);
                if (pose.isEmpty()) continue;
                ProjectionCanvasEntity projection = createPoseProjection(level, sourceCircle,
                        sourceDocument, selected, sourceFrame, manaId, pose.get(),
                        array.arrayId(), positionIndex, slot, context);
                if (projection != null) projections.add(projection);
            }
        }
        if (projections.isEmpty()) {
            Gyromancy.LOGGER.warn(
                    "[Projection] Position-driven projection for root glyph #{} has no valid slots",
                    boundary.glyphId());
            return new RuntimeHandle(Map.of());
        }
        EmitResult result = new EmitResult();
        for (ProjectionCanvasEntity projection : projections) {
            result.add(new EmittedObject(ID, ArrayObject.EntityRef.of(projection)));
        }
        return result.toRuntimeHandle();
    }

    private ProjectionCanvasEntity createPoseProjection(ServerLevel level, SourceCircle sourceCircle,
                                                        CanvasDocument sourceDocument, Set<UUID> selected,
                                                        SurfaceFrame sourceFrame, int manaId,
                                                        PositionValue pose, UUID arrayId,
                                                        int positionIndex, int slot,
                                                        OpRuntimeContext context) {
        Vec3 normal = pose.direction();
        if (normal.lengthSqr() < 1.0E-8) normal = sourceFrame.normal();
        normal = normal.normalize();
        Vec3 center = pose.position().add(arrowOffset(context, normal));
        // Each projection owns an independent document copy: the copy helper
        // regenerates glyph UUIDs on every call, so sharing one document would
        // make nested arrays collide.
        CanvasDocument document = WandProjectionService.copySelectedGlyphsForProjection(
                sourceDocument, selected, sourceCircle.circle(), sourceFrame, manaId);
        SurfaceFrame targetFrame = SurfaceFrame.facing(center, normal, new Vec3(0.0, 1.0, 0.0));
        ProjectionCanvasEntity projection = ProjectionCanvasEntity.createFixed(
                level, targetFrame, document);
        if (sizeOverride > 0.0F) projection.setProjectionSize(sizeOverride);
        projection.setPayload(List.of(new ProjectionPosePayload(
                arrayId, positionIndex, slot, MomentumOp.UpdateMode.DYNAMIC)));
        if (!level.addFreshEntity(projection)) {
            Gyromancy.LOGGER.warn(
                    "[Projection] Failed to add pose projection for root glyph #{} slot {}",
                    boundary.glyphId(), slot);
            return null;
        }
        // The entity can be added from inside another canvas' onAdded callback,
        // before the tracker emits StartTracking. Mirror the wand placement
        // path so an already tracking client receives the raster immediately.
        projection.broadcastSnapshot();
        return projection;
    }

    @Override
    public void deactivate(OpRuntimeContext context, Map<String, Object> scratchData) {
        EmitResult.discardEmittedEntities(context.level(), scratchData);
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

    /** Package-private per-tick arrow overlay used by the pose payload. */
    Vec3 arrowOffset(Function<PositionedGlyph, PositionedGlyph> liveGlyph, Vec3 normal) {
        return arrowOffset(liveGlyph, normal, Vec3.ZERO);
    }

    private Vec3 arrowOffset(OpRuntimeContext context, Vec3 normal) {
        return arrowOffset(glyph -> context.liveGlyph(glyph), normal, Vec3.ZERO);
    }

    /** Builds the initial PositionContext from the activation-time runtime. */
    private PositionContext positionContext(OpRuntimeContext context) {
        PositionedGlyph compileGlyph = context.arrayRootGlyph() != null
                ? context.arrayRootGlyph() : boundary;
        SurfaceFrame compileFrame = context.compileFrame() == null
                ? compileGlyph.surface() : context.compileFrame();
        SurfaceFrame activationFrame = context.activationFrame() == null
                ? compileFrame : context.activationFrame();
        Vec3 activationOrigin = context.origin() != null
                ? context.origin() : context.positionFor(boundary);
        SurfaceFrame liveFrame = context.frameFor(boundary);
        Vec3 liveOrigin = context.positionFor(boundary);
        long tick = context.level() == null ? 0L : context.level().getGameTime();
        PositionedGlyph liveGlyph = context.liveGlyph(compileGlyph);
        double arraySize = Math.max(liveGlyph.length(), liveGlyph.width());
        Vec3 arrayOrigin = context.array() == null
                ? liveGlyph.center() : context.array().rootCircleGlyph().center();
        Vec3 facing = liveFrame.normal();
        double gravity = 0.0;
        if (context.parent() instanceof MagicEffect effect) {
            gravity = effect.gravity();
            if (effect.entity() != null) facing = effect.entity().getLookAngle();
        }
        RandomSource random = context.level() == null
                ? RandomSource.create() : context.level().getRandom();
        return new PositionContext(
                new PositionContext.Reference(compileFrame, compileGlyph.center()),
                new PositionContext.Reference(activationFrame, activationOrigin),
                new PositionContext.Reference(liveFrame, liveOrigin), tick,
                arraySize, arrayOrigin, Vec3.ZERO, facing, gravity, random);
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
            PositionOp position = tryCompilePosition(input);
            if (position != null) {
                positions.add(position);
                continue;
            }
            if (sourceIndex < 0 && isOuterCircleInput(input)) sourceIndex = index;
        }
        float size = sizeBits.isEmpty() ? 0.0F : ShapeOp.decodeBinary(sizeBits);
        return new ResolvedParts(List.copyOf(positions), sourceIndex, size);
    }

    /**
     * Lenient position classification: a group that compiles into a PositionOp
     * becomes a pose provider, anything else stays a source-circle candidate.
     */
    private static PositionOp tryCompilePosition(OpInput input) {
        if (input instanceof OpInput.Op op && op.operator() instanceof PositionOp position) {
            return position;
        }
        if (!(input instanceof OpInput.RawGroup raw)) return null;
        try {
            CompileResult<CompiledOp> compiled = POSITION_COMPILER.compile(raw);
            if (compiled instanceof CompileResult.Success<CompiledOp> success
                    && success.value() instanceof PositionOp position) {
                return position;
            }
        } catch (RuntimeException exception) {
            Gyromancy.LOGGER.debug("[Projection] Rejected position group: {}",
                    exception.getMessage());
        }
        return null;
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
