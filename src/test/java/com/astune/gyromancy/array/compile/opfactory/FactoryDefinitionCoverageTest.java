package com.astune.gyromancy.array.compile.opfactory;

import com.astune.gyromancy.array.compile.GlobalCompiler;
import com.astune.gyromancy.array.compile.OpDefinition;
import com.astune.gyromancy.array.compile.OpDefinitionRegistry;
import com.astune.gyromancy.compile.operator.FireProjectileOp;
import com.astune.gyromancy.compile.position.PositionOpDefinitions;
import com.astune.gyromancy.compile.vector.VectorOpDefinitions;
import net.minecraft.resources.ResourceLocation;
import org.junit.jupiter.api.Test;

import java.util.ArrayList;
import java.util.HashSet;
import java.util.List;
import java.util.Set;

import static org.junit.jupiter.api.Assertions.assertInstanceOf;
import static org.junit.jupiter.api.Assertions.assertNotNull;
import static org.junit.jupiter.api.Assertions.assertTrue;

class FactoryDefinitionCoverageTest {
    @Test
    void knownSchemasMatchBuiltInDefinitions() {
        List<OpDefinition> definitions = new ArrayList<>();
        definitions.addAll(OpDefinitionRegistry.definitions());
        definitions.addAll(VectorOpDefinitions.definitions());
        definitions.addAll(PositionOpDefinitions.definitions());
        Set<ResourceLocation> ids = new HashSet<>();
        definitions.forEach(definition -> ids.add(definition.id()));

        for (ResourceLocation id : FactorySchemas.schemas().keySet()) {
            if ("element".equals(id.getPath())) continue;
            assertTrue(ids.contains(id), "No built-in definition for factory schema " + id);
        }
    }

    @Test
    void builtInDefinitionsCarryTheirFactorySchema() {
        List<OpDefinition> definitions = new ArrayList<>();
        definitions.addAll(OpDefinitionRegistry.definitions());
        definitions.addAll(VectorOpDefinitions.definitions());
        definitions.addAll(PositionOpDefinitions.definitions());

        for (OpDefinition definition : definitions) {
            if (FactorySchemas.schemaFor(definition.id()) == null) continue;
            FactoryOpDefinition factory = assertInstanceOf(
                    FactoryOpDefinition.class, definition);
            assertNotNull(factory.schema(), "Missing schema for " + definition.id());
        }
    }

    @Test
    void wrappingAddsASchemaToAKnownDefinition() {
        FactoryOpDefinition factory = assertInstanceOf(
                FactoryOpDefinition.class, FireProjectileOp.DEFINITION);
        assertNotNull(factory.schema());
    }

    @Test
    void compilerDefinitionsAreFactoryBacked() {
        List<OpDefinition> wrapped = new GlobalCompiler(
                OpDefinitionRegistry.definitions()).definitions();
        assertTrue(wrapped.stream()
                .filter(definition -> FactorySchemas.schemaFor(definition.id()) != null)
                .allMatch(definition -> definition instanceof FactoryOpDefinition));
    }
}
