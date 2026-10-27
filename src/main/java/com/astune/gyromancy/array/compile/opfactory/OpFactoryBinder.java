package com.astune.gyromancy.array.compile.opfactory;

import com.astune.gyromancy.array.compile.ArrayNode;
import com.astune.gyromancy.array.compile.CompileDiagnostic;
import com.astune.gyromancy.array.compile.CompileResult;
import com.astune.gyromancy.array.compile.GroupNode;
import com.astune.gyromancy.array.compile.OpInput;
import com.astune.gyromancy.array.compile.SequenceNode;
import com.astune.gyromancy.compile.operator.CompiledOp;
import com.astune.gyromancy.compile.operator.ShapeOp;
import com.astune.gyromancy.compile.position.PositionOp;
import com.astune.gyromancy.compile.vector.VectorOp;
import com.astune.gyromancy.symbol.SecretTextSymbol;

import java.util.ArrayList;
import java.util.List;

/** Pure structural binder for factory-owned Op parameters. */
public final class OpFactoryBinder {
    private final OpFactorySchema schema;

    public OpFactoryBinder(OpFactorySchema schema) {
        this.schema = schema;
    }

    public CompileResult<OpFactoryArguments> bind(List<OpInput> inputs) {
        OpFactoryArguments.Builder bound = OpFactoryArguments.builder();

        for (OpInput input : inputs) {
            CompileResult<OpFactoryParameter> parameter = switch (input) {
                case OpInput.Rune rune -> runeParameter(rune);
                case OpInput.Op op -> compiledParameter(op);
                case OpInput.RawGroup raw -> groupParameter(raw);
            };
            if (parameter instanceof CompileResult.Failure<OpFactoryParameter> failure) {
                return new CompileResult.Failure<>(failure.diagnostics());
            }
            OpFactoryParameter target = ((CompileResult.Success<OpFactoryParameter>) parameter).value();
            OpFactoryArgument argument = switch (input) {
                case OpInput.Rune rune -> new OpFactoryArgument(
                        target, rune, null, null, -1);
                case OpInput.Op op -> new OpFactoryArgument(
                        target, op, null, op.operator(), -1);
                case OpInput.RawGroup raw -> new OpFactoryArgument(
                        target, raw, payloadOf(raw), null, markerOf(raw));
            };
            bound.add(argument);
        }

        OpFactoryArguments arguments = bound.build();
        for (OpFactoryParameter parameter : schema.parameters()) {
            int count = arguments.count(parameter.name());
            if (count < parameter.min()) {
                return failure("factory_parameter_missing",
                        "Missing factory parameter " + parameter.name());
            }
            if (count > parameter.max()) {
                return failure("factory_parameter_duplicate",
                        "Too many bindings for factory parameter " + parameter.name());
            }
        }
        return new CompileResult.Success<>(arguments);
    }

    public OpFactorySchema schema() {
        return schema;
    }

    private CompileResult<OpFactoryParameter> runeParameter(OpInput.Rune rune) {
        List<OpFactoryParameter> candidates = new ArrayList<>();
        for (OpFactoryParameter parameter : schema.parameters()) {
            if (parameter.kind() == OpFactoryParameterKind.RUNE
                    && parameter.symbolId().equals(rune.glyph().symbolId())) {
                candidates.add(parameter);
            }
            if (parameter.kind() == OpFactoryParameterKind.SECRET_TEXT
                    && SecretTextSymbol.fromId(rune.glyph().symbolId()) != null) {
                candidates.add(parameter);
            }
        }
        return unique(candidates, "rune " + rune.glyph().symbolId());
    }

    private CompileResult<OpFactoryParameter> compiledParameter(OpInput.Op input) {
        List<OpFactoryParameter> candidates = new ArrayList<>();
        CompiledOp operator = input.operator();
        int marker = markerOf(input);
        for (OpFactoryParameter parameter : schema.parameters()) {
            boolean match = switch (parameter.kind()) {
                case SHAPE -> operator instanceof ShapeOp
                        && parameter.compiledFilter().test(operator);
                case VECTOR -> operator instanceof VectorOp
                        && parameter.compiledFilter().test(operator);
                case POSITION -> operator instanceof PositionOp
                        && parameter.compiledFilter().test(operator);
                case COMPILED -> parameter.compiledFilter().test(operator);
                default -> false;
            };
            if (!match) continue;

            OpFactoryQueue queue = schema.queueFor(parameter.name()).orElse(null);
            if (queue != null && queue.ordinalOf(parameter.name()) != marker) continue;
            candidates.add(parameter);
        }
        return unique(candidates, "compiled child " + operator.getClass().getSimpleName());
    }

    private static int markerOf(OpInput.Op input) {
        GroupNode sourceGroup = input.sourceGroup();
        if (sourceGroup != null) {
            int ordinal = OpFactoryMarkers.ordinalOf(sourceGroup.boundary().symbolId());
            if (ordinal >= 0) return ordinal;
        }
        if (input.operator().boundary() != null) {
            int ordinal = OpFactoryMarkers.ordinalOf(input.operator().boundary().symbolId());
            if (ordinal >= 0) return ordinal;
        }
        return 0;
    }

    private CompileResult<OpFactoryParameter> groupParameter(OpInput.RawGroup raw) {
        int marker = markerOf(raw);
        if (marker < 0) {
            return failure("factory_unknown_marker",
                    "Unknown parameter circle " + raw.boundary().symbolId());
        }

        List<OpFactoryParameter> candidates = marker == 0
                ? plainGroupParameters(raw.group())
                : schema.queueMembersAt(marker);
        if (candidates.isEmpty()) {
            return failure("factory_unknown_marker",
                    "No factory parameter owns circle ordinal " + marker);
        }
        return unique(candidates, "raw group ordinal " + marker);
    }

    private List<OpFactoryParameter> plainGroupParameters(GroupNode group) {
        List<OpFactoryParameter> queueMembers = schema.queueMembersAt(0).stream()
                .filter(parameter -> isGroupParameter(parameter.kind()))
                .filter(parameter -> parameter.groupFilter().test(group))
                .toList();
        if (!queueMembers.isEmpty()) return queueMembers;

        List<OpFactoryParameter> ungrouped = new ArrayList<>();
        for (OpFactoryParameter parameter : schema.parameters()) {
            if (isGroupParameter(parameter.kind())
                    && schema.queueFor(parameter.name()).isEmpty()
                    && parameter.groupFilter().test(group)) {
                ungrouped.add(parameter);
            }
        }
        return ungrouped;
    }

    private static boolean isGroupParameter(OpFactoryParameterKind kind) {
        return switch (kind) {
            case SHAPE, VECTOR, POSITION, RAW_GROUP -> true;
            default -> false;
        };
    }

    private static CompileResult<OpFactoryParameter> unique(
            List<OpFactoryParameter> candidates, String description) {
        if (candidates.isEmpty()) {
            return failure("factory_unknown_parameter",
                    "No factory parameter accepts " + description);
        }
        if (candidates.size() > 1) {
            return failure("factory_ambiguous_parameter",
                    "Multiple factory parameters accept " + description + ": "
                            + candidates.stream().map(OpFactoryParameter::name).toList());
        }
        return new CompileResult.Success<>(candidates.getFirst());
    }

    private static int markerOf(OpInput.RawGroup raw) {
        return OpFactoryMarkers.ordinalOf(raw.boundary().symbolId());
    }

    /**
     * Indexed circles are explicit address wrappers. When the tagged circle has
     * one inner group, that group is the payload; otherwise the tagged group is
     * itself the payload.
     */
    private static GroupNode payloadOf(OpInput.RawGroup raw) {
        int marker = markerOf(raw);
        if (marker <= 0) return raw.group();
        if (!(raw.group().body() instanceof SequenceNode sequence)) return raw.group();
        if (sequence.children().size() != 1) return raw.group();
        ArrayNode child = sequence.children().getFirst();
        return child instanceof GroupNode group ? group : raw.group();
    }

    private static <T> CompileResult<T> failure(String code, String message) {
        return new CompileResult.Failure<>(List.of(new CompileDiagnostic(code, message)));
    }
}