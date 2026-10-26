package com.astune.gyromancy.array.compile.opfactory;

import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Optional;

/** Immutable result of binding direct inputs against an {@link OpFactorySchema}. */
public final class OpFactoryArguments {
    private final Map<String, List<OpFactoryArgument>> arguments;

    OpFactoryArguments(Map<String, List<OpFactoryArgument>> arguments) {
        Map<String, List<OpFactoryArgument>> copy = new LinkedHashMap<>();
        arguments.forEach((name, values) -> copy.put(name, List.copyOf(values)));
        this.arguments = Map.copyOf(copy);
    }

    public List<OpFactoryArgument> all(String name) {
        return arguments.getOrDefault(name, List.of());
    }

    public Optional<OpFactoryArgument> first(String name) {
        return all(name).stream().findFirst();
    }

    public boolean has(String name) {
        return !all(name).isEmpty();
    }

    public int count(String name) {
        return all(name).size();
    }

    public Map<String, List<OpFactoryArgument>> asMap() {
        return arguments;
    }

    static Builder builder() {
        return new Builder();
    }

    static final class Builder {
        private final Map<String, List<OpFactoryArgument>> arguments = new LinkedHashMap<>();

        void add(OpFactoryArgument argument) {
            arguments.computeIfAbsent(argument.parameter().name(), ignored -> new ArrayList<>())
                    .add(argument);
        }

        OpFactoryArguments build() {
            return new OpFactoryArguments(arguments);
        }
    }
}
