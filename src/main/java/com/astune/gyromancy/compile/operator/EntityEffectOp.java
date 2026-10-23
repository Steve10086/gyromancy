package com.astune.gyromancy.compile.operator;

import com.astune.gyromancy.api.array.ArrayObject;
import com.astune.gyromancy.api.element.ElementType;
import com.astune.gyromancy.api.element.ManaElements;
import com.astune.gyromancy.api.symbol.PositionedGlyph;
import com.astune.gyromancy.array.compile.OpInput;
import com.astune.gyromancy.array.runtime.OpRuntimeContext;
import com.astune.gyromancy.array.runtime.RuntimeHandle;
import com.astune.gyromancy.array.runtime.emit.EmitResult;
import com.astune.gyromancy.array.runtime.emit.EmittedObject;
import com.astune.gyromancy.symbol.SymbolCatalog;
import net.minecraft.resources.ResourceLocation;
import net.minecraft.world.entity.Entity;
import net.minecraft.world.phys.Vec3;

import java.util.ArrayList;
import java.util.List;
import java.util.Map;

public abstract class EntityEffectOp implements CompiledOp, PersistentOp {
    protected static final int ELEMENT_EXCHANGE_INTERVAL = 10;
    private final ElementType element;
    private final ResourceLocation id;
    private final PositionedGlyph boundary;
    private final List<OpInput> matchedInputs;
    protected final List<OpInput> inputs;

    protected EntityEffectOp(ResourceLocation id, ElementType element, PositionedGlyph boundary,
                             List<OpInput> matchedInputs, List<OpInput> inputs) {
        this.id = id;
        this.element = element;
        this.boundary = boundary;
        this.matchedInputs = List.copyOf(matchedInputs);
        this.inputs = List.copyOf(inputs);
    }

    public PositionedGlyph boundary() {
        return boundary;
    }

    public ElementType primaryElement() {
        return element;
    }

    /** Builds a cost that charges {@code amount} of this effect's own element. */
    protected final ManaElements elementCost(double amount) {
        double[] values = new double[ElementType.COUNT];
        values[element.ordinal()] = amount;
        return new ManaElements(values);
    }

    public RuntimeHandle activateAt(OpRuntimeContext context, Vec3 origin) {
        return ((PersistentOp) this).activate(context.at(origin, new Vec3(0, 1, 0))); // worldY
    }

    protected List<EmitOp.Emission> emissions(OpRuntimeContext context, Vec3 basePosition) {
        OpRuntimeContext emissionContext = context == null
                ? OpRuntimeContext.empty().withEmissionOrigin(basePosition)
                : context.withEmissionOrigin(basePosition);
        List<EmitOp.Emission> resolved = List.of(defaultEmission(emissionContext, basePosition));
        for (OpInput input : inputs) {
            if (!(input instanceof OpInput.Op op)
                    || !(op.operator() instanceof EmitOp emitOp)) continue;
            List<EmitOp.Emission> transformed = new ArrayList<>();
            for (EmitOp.Emission emission : resolved) {
                transformed.addAll(emitOp.transformEmissions(
                        List.of(emission), emissionContext.withEmissionOrigin(emission.position())));
            }
            resolved = List.copyOf(transformed);
        }
        for (OpInput input : inputs) {
            if (!(input instanceof OpInput.Op op)
                    || !(op.operator() instanceof EntityEmissionModifier modifier)) continue;
            resolved = resolved.stream()
                    .map(emission -> modifier.modifyEntityEmission(emission,
                            emissionContext.withEmissionOrigin(emission.position())))
                    .toList();
        }
        return resolved;
    }

    protected List<EntityPayload> payload(List<? extends EntityPayload> defaults) {
        return payload(defaults, OpRuntimeContext.empty());
    }

    protected List<EntityPayload> payload(List<? extends EntityPayload> defaults,
                                          OpRuntimeContext context) {
        return payload(defaults, null, context);
    }

    protected List<EntityPayload> payload(List<? extends EntityPayload> defaults,
                                          EmitOp.Emission emission,
                                          OpRuntimeContext context) {
        List<EntityPayload> payload = new ArrayList<>(defaults);
        if (emission != null) payload.addAll(emission.payloads());
        for (OpInput input : inputs) {
            if (input instanceof OpInput.Op op
                    && op.operator() instanceof EntityPayloadContributor contributor) {
                contributor.contributeEntityPayloads(payload, context);
            }
        }
        return List.copyOf(payload);
    }

    private EmitOp.Emission defaultEmission(OpRuntimeContext context, Vec3 basePosition) {
        Vec3 velocity = Vec3.ZERO;
        double motionSum = 0.0;
        boolean hasMotion = false;
        for (OpInput input : inputs) {
            if (!(input instanceof OpInput.Rune rune) || !"arrow".equals(rune.symbolName())) continue;
            PositionedGlyph glyph = context == null ? rune.glyph() : context.liveGlyph(rune.glyph());
            double speed = glyph.length();
            motionSum += speed;
            hasMotion = true;
            Vec3 direction = glyph.front();
            if (direction.lengthSqr() >= 1e-8) {
                velocity = velocity.add(direction.normalize().scale(speed));
            }
        }
        double speed = velocity.length();
        Vec3 normal = context == null ? boundary.surface().normal() : context.normalFor(boundary);
        velocity = velocity.add(normal.scale(((motionSum - speed) + 0.2 * speed)));

        return new EmitOp.Emission(basePosition, velocity, motionSum, 1.0F, hasMotion);
    }

    public float scale() {
        return scaleFor(boundary);
    }

    public float scale(OpRuntimeContext context) {
        return scaleFor(context == null ? boundary : context.liveGlyph(boundary));
    }

    protected static final String INSTANT_START_TICK_KEY = "__instant_start_tick";

    protected static RuntimeHandle instantHandle(OpRuntimeContext context) {
        long startTick = context == null || context.level() == null
                ? 0L : context.level().getGameTime();
        return new RuntimeHandle(Map.of(INSTANT_START_TICK_KEY, startTick));
    }

    static boolean instantAlive(long startTick, long gameTime, int lifetimeTicks) {
        return lifetimeTicks >= 0 && gameTime >= startTick
                && gameTime - startTick < lifetimeTicks;
    }

    protected static boolean instantAlive(OpRuntimeContext context,
                                          Map<String, Object> scratchData,
                                          int lifetimeTicks) {
        if (context == null || context.level() == null || lifetimeTicks < 0
                || scratchData == null) return false;
        Object value = scratchData.get(INSTANT_START_TICK_KEY);
        if (!(value instanceof Number number)) return false;
        return instantAlive(number.longValue(), context.level().getGameTime(), lifetimeTicks);
    }

    protected static boolean anyEmittedEntityAlive(OpRuntimeContext context,
                                                   Map<String, Object> scratchData) {
        if (context == null || context.level() == null || scratchData == null) return false;
        for (EmittedObject object : EmitResult.emissions(scratchData)) {
            if (object.ref() instanceof ArrayObject.EntityRef ref
                    && ref.resolve(context.level()) instanceof Entity entity
                    && entity.isAlive()) {
                return true;
            }
        }
        return false;
    }

    @Override
    public ResourceLocation id() {
        return id;
    }

    @Override
    public List<OpInput> inputs() {
        return inputs;
    }

    /**
     * Rebuilds the concrete effect with materialized direct inputs. Every
     * runtime path of this family iterates {@link #inputs()}, so subclasses
     * must attach the stage-2 materialized children.
     */
    @Override
    public abstract EntityEffectOp copyWithInputs(List<OpInput> inputs);

    public List<OpInput> matchedInputs() {
        return matchedInputs;
    }

    @Override
    public int color() {
        return SymbolCatalog.glyphColorFor(ResourceLocation.fromNamespaceAndPath("gyromancy",
                ElementSymbolNames.symbolName(element)));
    }

    private static float scaleFor(PositionedGlyph circle) {
        double area = Math.max(0.0, circle.length() * circle.width());
        return (float)Math.max(0.1F, Math.sqrt(area) * 0.5);
    }

    private static final class ElementSymbolNames {
        private static String symbolName(ElementType element) {
            return switch (element) {
                case FIRE -> "fire";
                case WATER -> "water";
                case MANA -> "mana";
                case WIND -> "wind";
                case EARTH -> "earth";
                case LIGHT -> "light";
                case DARK -> "dark";
                case SPACE -> "space";
                case TIME -> "time";
            };
        }
    }
}
