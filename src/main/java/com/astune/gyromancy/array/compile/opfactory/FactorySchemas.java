package com.astune.gyromancy.array.compile.opfactory;

import com.astune.gyromancy.Gyromancy;
import com.astune.gyromancy.api.symbol.SymbolRole;
import com.astune.gyromancy.array.compile.GroupNode;
import com.astune.gyromancy.compile.operator.CompiledOp;
import com.astune.gyromancy.compile.operator.EmitOp;
import com.astune.gyromancy.compile.operator.EntityEffectOp;
import com.astune.gyromancy.compile.operator.EntityEmissionModifier;
import com.astune.gyromancy.compile.operator.EntityPayloadContributor;
import com.astune.gyromancy.compile.operator.MomentumOp;
import com.astune.gyromancy.compile.operator.PersistentOp;
import com.astune.gyromancy.compile.operator.SecretTextOp;
import com.astune.gyromancy.compile.operator.ShapeOp;
import com.astune.gyromancy.compile.vector.VectorOp;
import net.minecraft.resources.ResourceLocation;

import java.util.List;
import java.util.Map;
import java.util.function.Predicate;

/** Explicit factory contracts for the built-in Op definitions. */
public final class FactorySchemas {
    private static final int MANY = Integer.MAX_VALUE;

    private static final Map<ResourceLocation, OpFactorySchema> SCHEMAS = Map.ofEntries(
            entry("secret_text", schema(
                    secretText("value", 1, MANY))),            // Global projectiles and effects.
            entry("fireball", schema(
                    rune("fire", "fire", 1, 1),
                    rune("arrow", "arrow", 0, MANY),
                    rune("engaging", "engaging", 0, MANY),
                    rune("fix", "fix", 0, MANY),
                    compiledAny("effects", 0, MANY))),
            entry("water_projectile", schema(
                    rune("water", "water", 1, 1),
                    rune("arrow", "arrow", 0, MANY),
                    rune("engaging", "engaging", 0, MANY),
                    rune("fix", "fix", 0, MANY),
                    compiledAny("effects", 0, MANY))),
            entry("mana_projectile", schema(
                    rune("mana", "mana", 1, 1),
                    rune("arrow", "arrow", 0, MANY),
                    rune("revert", "revert", 0, MANY),
                    compiledAny("effects", 0, MANY))),
            entry("tornado_projectile", schema(
                    rune("wind", "wind", 1, 1),
                    rune("engaging", "engaging", 0, MANY),
                    rune("revert", "revert", 0, MANY),
                    compiledAny("effects", 0, MANY))),
            entry("illumination", schema(
                    rune("star", "star", 1, 1),
                    rune("arrow", "arrow", 0, MANY),
                    rune("engaging", "engaging", 0, MANY),
                    rune("fix", "fix", 0, MANY),
                    compiledAny("effects", 0, MANY))),
            entry("crush", schema(
                    rune("earth", "earth", 1, 1),
                    rune("revert", "revert", 1, 1),
                    rune("arrow", "arrow", 0, MANY),
                    rune("arrow_up", "arrow_up", 0, MANY),
                    compiledAny("effects", 0, MANY))),
            entry("light_sword", schema(
                    rune("star", "star", 1, 1),
                    rune("motion", "motion", 1, 1))),
            entry("aggregation_field", schema(
                    rune("earth", "earth", 1, 1),
                    rune("drain", "drain", 1, 1),
                    rune("engaging", "engaging", 0, MANY),
                    compiled("shape", ShapeOp.class, 1, 1))),
            entry("wind_field", schema(
                    rune("wind", "wind", 1, 1),
                    rune("split", "split", 1, 1),
                    rune("arrow", "arrow", 0, MANY),
                    rune("revert", "revert", 0, MANY),
                    compiled("shape", ShapeOp.class, 0, 1),
                    compiled("parts", op -> !(op instanceof ShapeOp)
                            && !(op instanceof MomentumOp)
                            && (op instanceof EmitOp
                                    || op instanceof EntityEmissionModifier
                                    || op instanceof EntityPayloadContributor), 0, MANY))),
            entry("mana_field", schema(
                    rune("mana", "mana", 1, 1),
                    rune("curl", "curl", 1, 1),
                    compiled("shape", ShapeOp.class, 0, 1),
                    compiled("parts", op -> !(op instanceof ShapeOp)
                            && !(op instanceof MomentumOp)
                            && (op instanceof EmitOp
                                    || op instanceof EntityEmissionModifier
                                    || op instanceof EntityPayloadContributor), 0, MANY))),
            entry("momentum_motion", schema(
                    rune("motion", "motion", 1, 1),
                    rune("arrow", "arrow", 0, MANY),
                    rune("arrow_up", "arrow_up", 0, MANY),
                    rune("loop", "loop", 0, 1),
                    rune("drain", "drain", 0, 1),
                    vector("vector", 0, MANY, role(SymbolRole.OUTER_CIRCLE)),
                    compiled("acceleration", MomentumOp.class, 0, 1))),
            entry("placement_emit", schema(
                    rune("split", "split", 1, 1),
                    rune("arrow", "arrow", 0, MANY),
                    rune("arrow_up", "arrow_up", 0, MANY),
                    rune("loop", "loop", 0, MANY),
                    position("positions", 0, MANY, role(SymbolRole.OUTER_CIRCLE)))),
            entry("projection", schema(List.of(
                    rune("star", "star", 1, 1),
                    rune("split", "split", 1, 1),
                    rune("arrow", "arrow", 0, MANY),
                    rune("arrow_up", "arrow_up", 0, MANY),
                    secretText("secret", 0, MANY),
                    compiled("emit", EmitOp.class, 0, 1),
                    rawGroup("source", 1, 1, role(SymbolRole.OUTER_CIRCLE))),
                    "projection", "emit", "source")),
            entry("loop", schema(
                    rune("loop", "loop", 1, 1),
                    compiled("child", PersistentOp.class, 1, 1))),
            entry("on_discard", schema(
                    rune("cross", "cross", 1, 1),
                    compiled("effects", EntityEffectOp.class::isInstance, 0, MANY))),
            entry("timed_trigger", schema(
                    rune("curl", "curl", 1, 1),
                    secretText("delay", 1, MANY),
                    compiled("effects", PersistentOp.class, 0, MANY))),
            entry("rotation", schema(
                    rune("drain", "drain", 1, 1),
                    rune("revert", "revert", 0, MANY))),
            entry("field_shape", schema(List.of(
                    rune("fix", "fix", 1, 1),
                    rune("split", "split", 0, 1),
                    compiled("length", SecretTextOp.class, 1, 1),
                    compiled("width", SecretTextOp.class, 1, 1),
                    compiled("height", SecretTextOp.class, 1, 1),
                    rawGroup("circular", 0, 1, ShapeOp::isCircularSelector)),
                    "dimensions", "length", "width", "height")),
            entry("wireless", schema(
                    rune("space", "space", 1, 1),
                    secretText("key", 1, MANY),
                    source("source", 0, 1, role(SymbolRole.OUTER_CIRCLE)))),
            entry("element", schema(
                    rune("engaging", "engaging", 1, 1),
                    rune("mana", "mana", 0, MANY),
                    rune("fire", "fire", 0, MANY),
                    rune("water", "water", 0, MANY),
                    rune("earth", "earth", 0, MANY),
                    rune("wind", "wind", 0, MANY),
                    rune("light", "light", 0, MANY),
                    rune("dark", "dark", 0, MANY),
                    rune("space", "space", 0, MANY),
                    rune("time", "time", 0, MANY))),

            // Vector domain.
            entry("vector_direction", schema(
                    rune("arrow", "arrow", 1, MANY),
                    rune("arrow_up", "arrow_up", 0, MANY),
                    rune("revert", "revert", 0, MANY),
                    rune("curl", "curl", 0, MANY),
                    secretText("scale", 0, MANY),
                    compiled("compiled", VectorOp.class, 0, MANY),
                    vector("raw", 0, MANY, role(SymbolRole.OUTER_CIRCLE)))),
            entry("vector_velocity", schema(
                    rune("arrow", "arrow", 0, MANY),
                    rune("arrow_up", "arrow_up", 1, MANY),
                    rune("revert", "revert", 0, MANY),
                    rune("curl", "curl", 0, MANY),
                    secretText("scale", 0, MANY),
                    compiled("compiled", VectorOp.class, 0, MANY),
                    vector("raw", 0, MANY, role(SymbolRole.OUTER_CIRCLE)))),
            entry("vector_raw_group", schema(
                    vector("raw", 1, MANY),
                    rune("revert", "revert", 0, MANY),
                    rune("curl", "curl", 0, MANY),
                    secretText("scale", 0, MANY),
                    compiled("compiled", VectorOp.class, 0, MANY))),
            entry("vector_rotation", schema(
                    rune("loop", "loop", 1, 1),
                    rune("arrow", "arrow", 0, MANY),
                    rune("arrow_up", "arrow_up", 0, MANY),
                    rune("revert", "revert", 0, MANY),
                    secretText("scale", 0, MANY),
                    compiled("compiled", VectorOp.class, 0, MANY),
                    vector("raw", 0, MANY, role(SymbolRole.OUTER_CIRCLE)))),
            entry("vector_static_rotation", schema(
                    rune("drain", "drain", 1, 1),
                    rune("arrow", "arrow", 0, MANY),
                    rune("arrow_up", "arrow_up", 0, MANY),
                    rune("revert", "revert", 0, MANY),
                    rune("curl", "curl", 0, MANY),
                    secretText("scale", 0, MANY),
                    compiled("compiled", VectorOp.class, 0, MANY),
                    vector("raw", 0, MANY, role(SymbolRole.OUTER_CIRCLE)))),
            entry("vector_array_normal", schema(
                    rune("engaging", "engaging", 1, 1),
                    rune("revert", "revert", 0, MANY),
                    secretText("scale", 0, MANY))),
            entry("vector_speed", schema(
                    rune("engaging", "engaging", 1, 1),
                    rune("curl", "curl", 1, 1),
                    rune("revert", "revert", 0, MANY),
                    secretText("scale", 0, MANY))),
            entry("vector_gravity", schema(
                    rune("space", "space", 1, 1),
                    rune("revert", "revert", 0, MANY),
                    secretText("scale", 0, MANY))),

            // Position domain.
            entry("engaging", schema(
                    rune("engaging", "engaging", 1, 1),
                    rune("revert", "revert", 0, MANY),
                    secretText("scale", 0, MANY),
                    position("positions", 0, MANY)))
    );

    private FactorySchemas() {}

    public static OpFactorySchema schemaFor(ResourceLocation id) {
        return SCHEMAS.get(id);
    }

    public static Map<ResourceLocation, OpFactorySchema> schemas() {
        return SCHEMAS;
    }

    private static Map.Entry<ResourceLocation, OpFactorySchema> entry(
            String path, OpFactorySchema schema) {
        return Map.entry(id(path), schema);
    }

    private static OpFactorySchema schema(OpFactoryParameter... parameters) {
        return new OpFactorySchema(List.of(parameters), List.of());
    }

    private static OpFactorySchema schema(List<OpFactoryParameter> parameters,
                                          String queueId, String... members) {
        OpFactorySchema.Builder builder = OpFactorySchema.builder();
        parameters.forEach(builder::parameter);
        builder.queue(queueId, members);
        return builder.build();
    }

    private static OpFactoryParameter rune(String name, String path, int min, int max) {
        return OpFactoryParameter.rune(name, id(path), min, max);
    }

    private static OpFactoryParameter secretText(String name, int min, int max) {
        return OpFactoryParameter.secretText(name, min, max);
    }

    private static OpFactoryParameter compiledAny(String name, int min, int max) {
        return OpFactoryParameter.compiledAny(name, min, max);
    }

    private static OpFactoryParameter vector(String name, int min, int max) {
        return OpFactoryParameter.vector(name, min, max);
    }

    private static OpFactoryParameter vector(String name, int min, int max,
                                             Predicate<GroupNode> filter) {
        return OpFactoryParameter.vector(name, min, max, filter);
    }

    private static OpFactoryParameter position(String name, int min, int max) {
        return position(name, min, max, ignored -> true);
    }

    private static OpFactoryParameter position(String name, int min, int max,
                                               Predicate<GroupNode> filter) {
        return OpFactoryParameter.position(name, min, max, filter);
    }

    private static OpFactoryParameter source(String name, int min, int max,
                                             Predicate<GroupNode> filter) {
        return OpFactoryParameter.source(name, min, max, filter);
    }

    private static OpFactoryParameter compiled(String name, Predicate<CompiledOp> filter,
                                               int min, int max) {
        return OpFactoryParameter.compiled(name, filter, min, max);
    }

    private static OpFactoryParameter compiled(String name,
                                               Class<? extends CompiledOp> type,
                                               int min, int max) {
        return OpFactoryParameter.compiled(name, type, min, max);
    }

    private static OpFactoryParameter rawGroup(String name, int min, int max) {
        return OpFactoryParameter.rawGroup(name, min, max);
    }

    private static OpFactoryParameter rawGroup(String name, int min, int max,
                                               Predicate<GroupNode> filter) {
        return OpFactoryParameter.rawGroup(name, min, max, filter);
    }

    private static Predicate<GroupNode> role(SymbolRole role) {
        return group -> group != null && group.boundary() != null
                && group.boundary().role() == role;
    }

    private static ResourceLocation id(String path) {
        return ResourceLocation.fromNamespaceAndPath(Gyromancy.MODID, path);
    }
}
