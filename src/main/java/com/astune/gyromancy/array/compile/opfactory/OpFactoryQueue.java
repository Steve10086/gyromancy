package com.astune.gyromancy.array.compile.opfactory;

import java.util.List;
import java.util.Objects;

/**
 * An Op-owned ordering queue. Member index 0 uses a plain outer circle;
 * member index {@code n} uses {@code outer_circle_n}.
 */
public record OpFactoryQueue(String id, List<String> members) {
    public OpFactoryQueue {
        Objects.requireNonNull(id, "id");
        members = List.copyOf(members);
        if (members.isEmpty()) {
            throw new IllegalArgumentException("Parameter queue " + id + " cannot be empty");
        }
        if (new java.util.LinkedHashSet<>(members).size() != members.size()) {
            throw new IllegalArgumentException("Parameter queue " + id + " has duplicate members");
        }
    }

    public int ordinalOf(String parameterName) {
        return members.indexOf(parameterName);
    }
}
