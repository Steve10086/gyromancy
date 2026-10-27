package com.astune.gyromancy.array.hint;

import com.astune.gyromancy.Gyromancy;
import com.astune.gyromancy.api.symbol.SymbolRole;
import com.astune.gyromancy.array.compile.OpDefinition;
import com.astune.gyromancy.array.compile.OpDefinitionRegistry;
import com.astune.gyromancy.array.compile.OpInput;
import com.astune.gyromancy.array.compile.OpInputMatcher;
import com.astune.gyromancy.compile.operator.CompiledOp;
import com.astune.gyromancy.compile.operator.PersistentOp;
import com.astune.gyromancy.compile.position.PositionOpDefinitions;
import com.astune.gyromancy.compile.vector.VectorOpDefinitions;
import net.minecraft.network.chat.Component;
import net.minecraft.resources.ResourceLocation;

import java.util.Collection;
import java.util.LinkedHashMap;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Map;
import java.util.Set;

/** Language and display catalog shared by every rune syntax hint surface. */
public final class OpHintCatalog {
    private static final String PREFIX = "hint.gyromancy.";
    private static final List<OpDefinition> GLOBAL_DEFINITIONS =
            List.copyOf(OpDefinitionRegistry.definitions());
    private static final List<OpDefinition> POSITION_DEFINITIONS =
            List.copyOf(PositionOpDefinitions.definitions());
    private static final List<OpDefinition> VECTOR_DEFINITIONS =
            VectorOpDefinitions.definitions().stream()
                    .filter(definition -> !"vector_raw_group".equals(definition.id().getPath()))
                    .toList();
    private static final List<OpDefinition> LOCAL_DEFINITIONS = buildLocalDefinitions();
    private static final List<OpDefinition> ALL_DEFINITIONS = buildAllDefinitions();
    private static final Set<ResourceLocation> POSITION_IDS = ids(POSITION_DEFINITIONS);
    private static final Set<ResourceLocation> VECTOR_IDS = ids(VECTOR_DEFINITIONS);
    private static final Map<ResourceLocation, OpDefinition> DEFINITIONS_BY_ID =
            definitionsById(ALL_DEFINITIONS);

    private OpHintCatalog() {}

    public static List<OpDefinition> globalDefinitions() {
        return GLOBAL_DEFINITIONS;
    }

    public static List<OpDefinition> localDefinitions() {
        return LOCAL_DEFINITIONS;
    }

    public static List<OpDefinition> allDefinitions() {
        return ALL_DEFINITIONS;
    }

    public static boolean isLocal(OpDefinition definition) {
        return definition != null && clusterKey(definition.id()) != null;
    }

    public static OpDefinition definitionFor(CompiledOp operator) {
        if (operator == null || operator.id() == null) return null;
        OpDefinition direct = DEFINITIONS_BY_ID.get(operator.id());
        if (direct != null) return direct;
        if ("momentum".equals(operator.id().getPath())) {
            return DEFINITIONS_BY_ID.get(ResourceLocation.fromNamespaceAndPath(
                    Gyromancy.MODID, "momentum_motion"));
        }
        return null;
    }

    public static List<OpInputMatcher> acceptedMatchers(CompiledOp operator) {
        OpDefinition definition = definitionFor(operator);
        return definition == null ? List.of() : definition.accepted();
    }

    /**
     * Accepted rune and specific child-Op modifiers. The generic
     * {@link CompiledOp} matcher is omitted because it has no single name.
     */
    public static List<Component> modifierRunes(CompiledOp operator) {
        OpDefinition definition = definitionFor(operator);
        if (definition == null) return List.of();
        return definition.accepted().stream()
                .filter(matcher -> matcher instanceof OpInputMatcher.Rune
                        || matcher instanceof OpInputMatcher.RuneId
                        || matcher instanceof OpInputMatcher.SecretTextRune
                        || (matcher instanceof OpInputMatcher.Op op
                        && op.operatorType() != CompiledOp.class))
                .map(OpHintCatalog::describeMatcher)
                .toList();
    }

    public static Component displayName(OpDefinition definition) {
        if (definition == null) {
            return Component.translatable(PREFIX + "unknown");
        }
        Component name = opName(definition.id());
        String cluster = clusterKey(definition.id());
        return cluster == null
                ? name
                : Component.translatable(PREFIX + "local_name",
                        Component.translatable(cluster), name);
    }

    public static Component displayName(CompiledOp operator) {
        if (operator == null) {
            return Component.translatable(PREFIX + "unknown");
        }
        OpDefinition definition = definitionFor(operator);
        if (definition != null) return displayName(definition);

        ResourceLocation id = operator.id();
        if (id != null) {
            Component name = Component.translatableWithFallback(opKey(id), id.getPath());
            String cluster = clusterKey(id);
            return cluster == null
                    ? name
                    : Component.translatable(PREFIX + "local_name",
                            Component.translatable(cluster), name);
        }
        return opTypeName(operator.getClass());
    }

    public static Component describeInput(OpInput input) {
        return switch (input) {
            case OpInput.Rune rune -> runeName(rune.glyph().symbolId());
            case OpInput.Op operator -> displayName(operator.operator());
            case OpInput.RawGroup ignored ->
                    Component.translatable(PREFIX + "unknown_structure");
        };
    }

    public static Component describeMatcher(OpInputMatcher matcher) {
        return switch (matcher) {
            case OpInputMatcher.Rune rune -> runeName(
                    ResourceLocation.fromNamespaceAndPath(Gyromancy.MODID, rune.symbolName()));
            case OpInputMatcher.RuneId rune -> runeName(rune.symbolId());
            case OpInputMatcher.Op operator -> opTypeName(operator.operatorType());
            case OpInputMatcher.BoundaryRole role -> Component.translatable(
                    PREFIX + "matcher.boundary", layerName(role.role()));
            case OpInputMatcher.RawGroupRole role -> Component.translatable(
                    PREFIX + "matcher.raw_group_role", layerName(role.role()));
            case OpInputMatcher.RawGroup ignored ->
                    Component.translatable(PREFIX + "matcher.raw_group");
            case OpInputMatcher.SecretTextRune ignored ->
                    Component.translatable(PREFIX + "matcher.secret_text");
            case OpInputMatcher.CompiledPredicate ignored ->
                    Component.translatable(PREFIX + "matcher.compiled");
            case OpInputMatcher.SourceGroupPredicate ignored ->
                    Component.translatable(PREFIX + "matcher.raw_group");
            case OpInputMatcher.RawGroupPredicate ignored ->
                    Component.translatable(PREFIX + "matcher.raw_group");
            case OpInputMatcher.AnyOf anyOf ->
                    describeMatcher(anyOf.matchers().getFirst());
        };
    }

    public static Component runeName(ResourceLocation symbolId) {
        if (symbolId == null) return Component.translatable(PREFIX + "unknown");
        return Component.translatableWithFallback(
                "symbol." + symbolId.getNamespace() + "." + symbolId.getPath(),
                symbolId.getPath());
    }

    public static Component layerName(SymbolRole role) {
        if (role == null) return Component.translatable(PREFIX + "unknown");
        return Component.translatableWithFallback(
                PREFIX + "layer." + role.getSerializedName(),
                role.getSerializedName());
    }

    private static Component opName(ResourceLocation id) {
        return Component.translatableWithFallback(opKey(id), id.getPath());
    }

    private static String opKey(ResourceLocation id) {
        return PREFIX + "op." + id.getPath();
    }

    private static Component opTypeName(Class<?> type) {
        if (type == CompiledOp.class) {
            return Component.translatable(PREFIX + "op_type.any_compiled");
        }
        if (type == PersistentOp.class) {
            return Component.translatable(PREFIX + "op_type.persistent");
        }
        return Component.translatableWithFallback(
                PREFIX + "op_type." + snakeCase(type.getSimpleName()),
                type.getSimpleName());
    }

    private static String clusterKey(ResourceLocation id) {
        if (id == null) return null;
        if (POSITION_IDS.contains(id)) return PREFIX + "cluster.position";
        if (VECTOR_IDS.contains(id)) return PREFIX + "cluster.vector";
        return null;
    }

    private static List<OpDefinition> buildLocalDefinitions() {
        Map<ResourceLocation, OpDefinition> result = new LinkedHashMap<>();
        for (OpDefinition definition : POSITION_DEFINITIONS) {
            result.putIfAbsent(definition.id(), definition);
        }
        for (OpDefinition definition : VECTOR_DEFINITIONS) {
            result.putIfAbsent(definition.id(), definition);
        }
        return List.copyOf(result.values());
    }

    private static List<OpDefinition> buildAllDefinitions() {
        Map<ResourceLocation, OpDefinition> result = new LinkedHashMap<>();
        for (OpDefinition definition : GLOBAL_DEFINITIONS) {
            result.putIfAbsent(definition.id(), definition);
        }
        for (OpDefinition definition : LOCAL_DEFINITIONS) {
            result.putIfAbsent(definition.id(), definition);
        }
        return List.copyOf(result.values());
    }

    private static Set<ResourceLocation> ids(Collection<? extends OpDefinition> definitions) {
        Set<ResourceLocation> result = new LinkedHashSet<>();
        for (OpDefinition definition : definitions) result.add(definition.id());
        return Set.copyOf(result);
    }

    private static Map<ResourceLocation, OpDefinition> definitionsById(
            Collection<? extends OpDefinition> definitions) {
        Map<ResourceLocation, OpDefinition> result = new LinkedHashMap<>();
        for (OpDefinition definition : definitions) {
            result.putIfAbsent(definition.id(), definition);
        }
        return Map.copyOf(result);
    }

    private static String snakeCase(String value) {
        if (value == null || value.isEmpty()) return "unknown";
        StringBuilder result = new StringBuilder(value.length() + 8);
        for (int index = 0; index < value.length(); index++) {
            char current = value.charAt(index);
            if (Character.isUpperCase(current)) {
                boolean previousLower = index > 0
                        && Character.isLowerCase(value.charAt(index - 1));
                boolean nextLower = index + 1 < value.length()
                        && Character.isLowerCase(value.charAt(index + 1));
                if (index > 0 && (previousLower || nextLower)) result.append('_');
                result.append(Character.toLowerCase(current));
            } else {
                result.append(current);
            }
        }
        return result.toString();
    }
}
