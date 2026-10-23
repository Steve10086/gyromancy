package com.astune.gyromancy.client.hint;

import com.astune.gyromancy.array.compile.OpDefinition;
import com.astune.gyromancy.array.hint.OpHintCatalog;
import com.astune.gyromancy.array.hint.SyntaxModel;
import net.minecraft.ChatFormatting;
import net.minecraft.network.chat.Component;

import java.util.ArrayList;
import java.util.List;

/** Builds every user-visible syntax hint line from acquired hint data. */
public final class RuneHintPresenter {
    private static final String PREFIX = "hint.gyromancy.";

    private RuneHintPresenter() {}

    public static List<Component> world(RuneHintData data) {
        return lines(data);
    }

    public static List<Component> canvas(RuneHintData data) {
        return lines(data);
    }

    private static List<Component> lines(RuneHintData data) {
        List<Component> lines = new ArrayList<>();
        lines.add(Component.translatable(PREFIX + "rune",
                OpHintCatalog.runeName(data.symbolId())));
        if (!data.hasStructure()) return List.copyOf(lines);

        SyntaxModel.Hover hint = data.hint().orElseThrow();
        if (hint.runtimeOp() == null) {
            lines.add(Component.translatable(PREFIX + "structure",
                    Component.translatable(PREFIX + "unknown_structure")));
        } else {
            Component structure = OpHintCatalog.displayName(hint.runtimeOp());
            List<Component> modifiers = OpHintCatalog.modifierRunes(hint.runtimeOp());
            lines.add(modifiers.isEmpty()
                    ? Component.translatable(PREFIX + "structure", structure)
                    : Component.translatable(PREFIX + "structure_with_modifiers",
                            structure, join(modifiers, Component.literal("|"))));
        }

        OpDefinition selected = OpHintCatalog.definitionFor(hint.runtimeOp());
        hint.candidates().stream()
                .filter(definition -> selected == null
                        || !selected.id().equals(definition.id()))
                .forEach(definition -> lines.add(Component.literal("  ")
                        .append(OpHintCatalog.displayName(definition))
                        .withStyle(ChatFormatting.DARK_GRAY)));

        if (hint.runtimeOp() != null && !hint.inputs().isEmpty()) {
            List<Component> children = hint.inputs().stream()
                    .map(OpHintCatalog::describeInput)
                    .toList();
            lines.add(Component.translatable(PREFIX + "children",
                    join(children, Component.literal(", "))));
        }
        return List.copyOf(lines);
    }

    private static Component join(List<Component> parts, Component separator) {
        Component result = Component.empty();
        for (int index = 0; index < parts.size(); index++) {
            if (index > 0) result = result.copy().append(separator);
            result = result.copy().append(parts.get(index));
        }
        return result;
    }
}
