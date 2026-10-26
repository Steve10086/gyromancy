package com.astune.gyromancy.array.compile.opfactory;

import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Objects;
import java.util.Optional;

/** Static parameter layout supplied by one Op definition. */
public record OpFactorySchema(List<OpFactoryParameter> parameters,
                              List<OpFactoryQueue> queues) {
    public OpFactorySchema {
        parameters = List.copyOf(parameters);
        queues = List.copyOf(queues);

        Map<String, OpFactoryParameter> byName = new LinkedHashMap<>();
        for (OpFactoryParameter parameter : parameters) {
            if (byName.put(parameter.name(), parameter) != null) {
                throw new IllegalArgumentException("Duplicate factory parameter "
                        + parameter.name());
            }
        }

        Map<String, String> queueByParameter = new LinkedHashMap<>();
        for (OpFactoryQueue queue : queues) {
            if (queue.members().size() > OpFactoryMarkers.MAX_ORDINAL + 1) {
                throw new IllegalArgumentException("Queue " + queue.id()
                        + " exceeds the available parameter circles");
            }
            for (String member : queue.members()) {
                if (!byName.containsKey(member)) {
                    throw new IllegalArgumentException("Queue " + queue.id()
                            + " references unknown parameter " + member);
                }
                String previous = queueByParameter.put(member, queue.id());
                if (previous != null) {
                    throw new IllegalArgumentException("Parameter " + member
                            + " belongs to multiple queues: " + previous + ", " + queue.id());
                }
            }
        }
    }

    public Optional<OpFactoryParameter> parameter(String name) {
        for (OpFactoryParameter parameter : parameters) {
            if (parameter.name().equals(name)) return Optional.of(parameter);
        }
        return Optional.empty();
    }

    public Optional<OpFactoryQueue> queueFor(String parameterName) {
        for (OpFactoryQueue queue : queues) {
            if (queue.members().contains(parameterName)) return Optional.of(queue);
        }
        return Optional.empty();
    }

    public List<OpFactoryParameter> queueMembersAt(int ordinal) {
        List<OpFactoryParameter> result = new ArrayList<>();
        for (OpFactoryQueue queue : queues) {
            if (ordinal < 0 || ordinal >= queue.members().size()) continue;
            parameter(queue.members().get(ordinal)).ifPresent(result::add);
        }
        return List.copyOf(result);
    }

    public static Builder builder() {
        return new Builder();
    }

    public static final class Builder {
        private final List<OpFactoryParameter> parameters = new ArrayList<>();
        private final List<OpFactoryQueue> queues = new ArrayList<>();

        public Builder parameter(OpFactoryParameter parameter) {
            parameters.add(Objects.requireNonNull(parameter, "parameter"));
            return this;
        }

        public Builder queue(String id, String... members) {
            queues.add(new OpFactoryQueue(id, List.of(members)));
            return this;
        }

        public OpFactorySchema build() {
            return new OpFactorySchema(parameters, queues);
        }
    }
}
