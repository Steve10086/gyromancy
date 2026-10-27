package com.astune.gyromancy.array.compile;

import com.astune.gyromancy.api.symbol.SymbolRole;
import com.astune.gyromancy.compile.operator.CompiledOp;
import com.astune.gyromancy.symbol.SecretTextSymbol;
import net.minecraft.resources.ResourceLocation;

import java.util.List;
import java.util.function.Predicate;

public sealed interface OpInputMatcher permits OpInputMatcher.Rune, OpInputMatcher.RuneId,
        OpInputMatcher.Op, OpInputMatcher.BoundaryRole, OpInputMatcher.RawGroupRole,
        OpInputMatcher.RawGroup, OpInputMatcher.SecretTextRune,
        OpInputMatcher.CompiledPredicate, OpInputMatcher.SourceGroupPredicate,
        OpInputMatcher.RawGroupPredicate, OpInputMatcher.AnyOf {
    boolean matches(OpInput input);

    static OpInputMatcher rune(String symbolName) {
        return new Rune(symbolName);
    }

    static OpInputMatcher rune(ResourceLocation symbolId) {
        return new RuneId(symbolId);
    }

    static OpInputMatcher op(Class<? extends CompiledOp> operatorType) {
        return new Op(operatorType);
    }

    static OpInputMatcher boundary(SymbolRole role) {
        return new BoundaryRole(role);
    }

    static OpInputMatcher rawGroup(SymbolRole role) {
        return new RawGroupRole(role);
    }

    /** Matches a passive, uncompiled nested group with any boundary role. */
    static OpInputMatcher rawGroup() {
        return new RawGroup();
    }

    /** Matches any one of the distinct secret-text parameter runes. */
    static OpInputMatcher secretText() {
        return new SecretTextRune();
    }

    static OpInputMatcher opMatching(Predicate<CompiledOp> predicate) {
        return new CompiledPredicate(predicate);
    }

    static OpInputMatcher sourceGroupMatching(Predicate<GroupNode> predicate) {
        return new SourceGroupPredicate(predicate);
    }

    static OpInputMatcher rawGroupMatching(Predicate<GroupNode> predicate) {
        return new RawGroupPredicate(predicate);
    }

    static OpInputMatcher anyOf(List<OpInputMatcher> matchers) {
        return new AnyOf(List.copyOf(matchers));
    }

    record Rune(String symbolName) implements OpInputMatcher {
        @Override
        public boolean matches(OpInput input) {
            return input instanceof OpInput.Rune rune && symbolName.equals(rune.symbolName());
        }
    }

    record RuneId(ResourceLocation symbolId) implements OpInputMatcher {
        public RuneId {
            if (symbolId == null) throw new IllegalArgumentException("symbolId cannot be null");
        }

        @Override
        public boolean matches(OpInput input) {
            return input instanceof OpInput.Rune rune
                    && symbolId.equals(rune.glyph().symbolId());
        }
    }

    record Op(Class<? extends CompiledOp> operatorType) implements OpInputMatcher {
        @Override
        public boolean matches(OpInput input) {
            return input instanceof OpInput.Op op && operatorType.isInstance(op.operator());
        }
    }

    /** Matches a nested compiled group by the role of its enclosing glyph. */
    record BoundaryRole(SymbolRole role) implements OpInputMatcher {
        @Override
        public boolean matches(OpInput input) {
            return input instanceof OpInput.Op op
                    && op.operator().boundary() != null
                    && op.operator().boundary().role() == role;
        }
    }

    /** Matches only a failed, passive nested group by its boundary role. */
    record RawGroupRole(SymbolRole role) implements OpInputMatcher {
        @Override
        public boolean matches(OpInput input) {
            return input instanceof OpInput.RawGroup raw
                    && raw.boundary() != null
                    && raw.boundary().role() == role;
        }
    }

    /** Static matcher for any failed, passive nested group. */
    record RawGroup() implements OpInputMatcher {
        @Override
        public boolean matches(OpInput input) {
            return input instanceof OpInput.RawGroup;
        }
    }

    /** Static matcher for the whole secret-text rune family. */
    record SecretTextRune() implements OpInputMatcher {
        @Override
        public boolean matches(OpInput input) {
            return input instanceof OpInput.Rune rune
                    && SecretTextSymbol.fromId(rune.glyph().symbolId()) != null;
        }
    }

    record CompiledPredicate(Predicate<CompiledOp> predicate) implements OpInputMatcher {
        public CompiledPredicate {
            if (predicate == null) throw new IllegalArgumentException("predicate cannot be null");
        }

        @Override
        public boolean matches(OpInput input) {
            return input instanceof OpInput.Op op && predicate.test(op.operator());
        }
    }

    record SourceGroupPredicate(Predicate<GroupNode> predicate) implements OpInputMatcher {
        public SourceGroupPredicate {
            if (predicate == null) throw new IllegalArgumentException("predicate cannot be null");
        }

        @Override
        public boolean matches(OpInput input) {
            return input instanceof OpInput.Op op
                    && op.sourceGroup() != null
                    && predicate.test(op.sourceGroup());
        }
    }

    record RawGroupPredicate(Predicate<GroupNode> predicate) implements OpInputMatcher {
        public RawGroupPredicate {
            if (predicate == null) throw new IllegalArgumentException("predicate cannot be null");
        }

        @Override
        public boolean matches(OpInput input) {
            return input instanceof OpInput.RawGroup raw && predicate.test(raw.group());
        }
    }

    record AnyOf(List<OpInputMatcher> matchers) implements OpInputMatcher {
        public AnyOf {
            if (matchers == null || matchers.isEmpty()) {
                throw new IllegalArgumentException("AnyOf needs at least one matcher");
            }
        }

        @Override
        public boolean matches(OpInput input) {
            return matchers.stream().anyMatch(matcher -> matcher.matches(input));
        }
    }
}
