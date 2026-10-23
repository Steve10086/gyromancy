package com.astune.gyromancy.array.hint;

import com.astune.gyromancy.array.compile.ArrayCompilePipeline;
import com.astune.gyromancy.array.compile.ArrayNode;
import com.astune.gyromancy.array.compile.CompileDiagnostic;
import com.astune.gyromancy.array.compile.CompileResult;
import com.astune.gyromancy.array.compile.GroupCompiler;
import com.astune.gyromancy.array.compile.GroupNode;
import com.astune.gyromancy.array.compile.OpDefinition;
import com.astune.gyromancy.array.compile.OpInput;
import com.astune.gyromancy.array.compile.SequenceNode;
import com.astune.gyromancy.array.compile.StaticResolveContext;
import com.astune.gyromancy.array.compile.SymbolNode;
import com.astune.gyromancy.api.symbol.PositionedGlyph;
import com.astune.gyromancy.compile.operator.CompiledOp;
import net.minecraft.resources.ResourceLocation;

import java.util.ArrayList;
import java.util.Collection;
import java.util.Collections;
import java.util.IdentityHashMap;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Optional;
import java.util.Set;
import java.util.UUID;

/**
 * Temporary in-memory compilation of an already authored structure tree.
 * No array is registered or activated.
 */
public final class SyntaxModel {
    private final GroupNode root;
    private final CompiledOp runtimeRoot;
    private final List<CompileDiagnostic> diagnostics;
    private final Map<UUID, GroupHint> groupByGlyph;
    private final Map<UUID, CompiledOp> ownerByGlyph;

    private SyntaxModel(GroupNode root, CompiledOp runtimeRoot,
                        List<CompileDiagnostic> diagnostics,
                        Map<UUID, GroupHint> groupByGlyph,
                        Map<UUID, CompiledOp> ownerByGlyph) {
        this.root = root;
        this.runtimeRoot = runtimeRoot;
        this.diagnostics = List.copyOf(diagnostics);
        this.groupByGlyph = Map.copyOf(groupByGlyph);
        this.ownerByGlyph = Map.copyOf(ownerByGlyph);
    }

    public static SyntaxModel analyze(
            GroupNode root,
            Collection<? extends OpDefinition> globalDefinitions,
            Collection<? extends OpDefinition> localDefinitions) {
        List<OpDefinition> globals = List.copyOf(globalDefinitions);
        List<OpDefinition> locals = List.copyOf(localDefinitions);
        CompiledOp runtimeRoot = null;
        List<CompileDiagnostic> diagnostics = List.of();
        try {
            CompileResult<ArrayCompilePipeline.Result> result =
                    new ArrayCompilePipeline(globals).compileDetailed(
                            root,
                            new StaticResolveContext(null, null, globals,
                                    root.boundary(), List.of()),
                            false);
            if (result instanceof CompileResult.Success<ArrayCompilePipeline.Result> success) {
                runtimeRoot = success.value().runtimeModel().root();
            } else if (result instanceof CompileResult.Failure<
                    ArrayCompilePipeline.Result> failure) {
                diagnostics = failure.diagnostics();
            }
        } catch (RuntimeException exception) {
            diagnostics = List.of(new CompileDiagnostic(
                    "hint_compile_error",
                    exception.getMessage() == null
                            ? exception.getClass().getSimpleName()
                            : exception.getMessage()));
        }

        Map<UUID, CompiledOp> owners = new LinkedHashMap<>();
        collectRuntime(runtimeRoot, owners,
                Collections.newSetFromMap(new IdentityHashMap<>()));
        Map<UUID, GroupHint> groups = new LinkedHashMap<>();
        visit(root, owners, globals, locals, groups);
        return new SyntaxModel(root, runtimeRoot, diagnostics, groups, owners);
    }

    public GroupNode root() {
        return root;
    }

    public CompiledOp runtimeRoot() {
        return runtimeRoot;
    }

    public List<CompileDiagnostic> diagnostics() {
        return diagnostics;
    }

    public Optional<Hover> hover(UUID glyphUuid) {
        if (glyphUuid == null) return Optional.empty();
        GroupHint group = groupByGlyph.get(glyphUuid);
        CompiledOp owner = ownerByGlyph.get(glyphUuid);
        if (group == null && owner == null) return Optional.empty();
        List<OpDefinition> candidates = group == null ? List.of() : group.candidates();
        List<OpInput> inputs = owner != null
                ? owner.inputs()
                : group == null ? List.of() : group.inputs();
        return Optional.of(new Hover(owner, candidates, inputs));
    }

    private static GroupHint visit(
            GroupNode group,
            Map<UUID, CompiledOp> owners,
            List<OpDefinition> globalDefinitions,
            List<OpDefinition> localDefinitions,
            Map<UUID, GroupHint> groups) {
        List<OpInput> inputs = directInputs(group, owners);
        List<OpInput> rawInputs = directRawInputs(group);
        List<OpDefinition> candidates = merge(
                GroupCompiler.matchingDefinitions(inputs, globalDefinitions),
                GroupCompiler.matchingDefinitions(rawInputs, localDefinitions));
        GroupHint hint = new GroupHint(
                group.boundary(),
                owners.get(group.boundary().glyphUuid()),
                candidates,
                inputs);
        groups.put(group.boundary().glyphUuid(), hint);

        if (group.body() instanceof SequenceNode sequence) {
            for (ArrayNode child : sequence.children()) {
                if (child instanceof SymbolNode symbol) {
                    groups.put(symbol.glyph().glyphUuid(), hint);
                } else if (child instanceof GroupNode nested) {
                    visit(nested, owners, globalDefinitions, localDefinitions, groups);
                }
            }
        }
        return hint;
    }

    private static List<OpInput> directInputs(
            GroupNode group, Map<UUID, CompiledOp> owners) {
        if (!(group.body() instanceof SequenceNode sequence)) return List.of();
        List<OpInput> inputs = new ArrayList<>(sequence.children().size());
        for (ArrayNode child : sequence.children()) {
            if (child instanceof SymbolNode symbol) {
                inputs.add(new OpInput.Rune(symbol.glyph()));
            } else if (child instanceof GroupNode nested) {
                CompiledOp compiled = owners.get(nested.boundary().glyphUuid());
                inputs.add(compiled == null
                        ? new OpInput.RawGroup(nested, List.of())
                        : new OpInput.Op(compiled, nested));
            }
        }
        return List.copyOf(inputs);
    }

    private static List<OpInput> directRawInputs(GroupNode group) {
        if (!(group.body() instanceof SequenceNode sequence)) return List.of();
        List<OpInput> inputs = new ArrayList<>(sequence.children().size());
        for (ArrayNode child : sequence.children()) {
            if (child instanceof SymbolNode symbol) {
                inputs.add(new OpInput.Rune(symbol.glyph()));
            } else if (child instanceof GroupNode nested) {
                inputs.add(new OpInput.RawGroup(nested, List.of()));
            }
        }
        return List.copyOf(inputs);
    }

    private static void collectRuntime(
            CompiledOp operator,
            Map<UUID, CompiledOp> owners,
            Set<CompiledOp> seen) {
        if (operator == null || !seen.add(operator)) return;
        PositionedGlyph boundary = operator.boundary();
        if (boundary != null) owners.put(boundary.glyphUuid(), operator);
        for (OpInput input : operator.inputs()) {
            switch (input) {
                case OpInput.Rune rune -> owners.put(rune.glyph().glyphUuid(), operator);
                case OpInput.Op child -> collectRuntime(child.operator(), owners, seen);
                case OpInput.RawGroup ignored -> {
                }
            }
        }
    }

    private static List<OpDefinition> merge(
            List<OpDefinition> first, List<OpDefinition> second) {
        Map<ResourceLocation, OpDefinition> merged = new LinkedHashMap<>();
        for (OpDefinition definition : first) merged.putIfAbsent(definition.id(), definition);
        for (OpDefinition definition : second) merged.putIfAbsent(definition.id(), definition);
        return List.copyOf(merged.values());
    }

    public record GroupHint(
            PositionedGlyph boundary,
            CompiledOp runtimeOp,
            List<OpDefinition> candidates,
            List<OpInput> inputs
    ) {
        public GroupHint {
            candidates = List.copyOf(candidates);
            inputs = List.copyOf(inputs);
        }
    }

    public record Hover(
            CompiledOp runtimeOp,
            List<OpDefinition> candidates,
            List<OpInput> inputs
    ) {
        public Hover {
            candidates = List.copyOf(candidates);
            inputs = List.copyOf(inputs);
        }

        public boolean compiled() {
            return runtimeOp != null;
        }
    }
}
