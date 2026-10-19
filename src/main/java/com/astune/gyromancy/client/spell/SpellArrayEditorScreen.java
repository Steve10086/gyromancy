package com.astune.gyromancy.client.spell;

import com.astune.gyromancy.api.symbol.SymbolRole;
import com.astune.gyromancy.array.spell.SpellArrayConfig;
import com.astune.gyromancy.array.spell.SpellArrayLayout;
import com.astune.gyromancy.array.spell.SpellArrayNodeSpec;
import com.astune.gyromancy.array.spell.SpellSymbolOrientation;
import com.astune.gyromancy.client.ui.ScreenUiLayout;
import com.astune.gyromancy.client.ui.UiKey;
import com.astune.gyromancy.network.SubmitSpellArrayConfigPacket;
import com.astune.gyromancy.registry.ModSymbols;
import com.astune.gyromancy.symbol.Symbol;
import com.astune.gyromancy.ui.layout.UiLayout;
import com.astune.gyromancy.ui.layout.UiRect;
import net.minecraft.client.gui.GuiGraphics;
import net.minecraft.client.gui.components.Button;
import net.minecraft.client.gui.screens.Screen;
import net.minecraft.network.chat.Component;
import net.minecraft.resources.ResourceLocation;
import net.minecraft.world.InteractionHand;
import net.neoforged.neoforge.network.PacketDistributor;
import org.lwjgl.glfw.GLFW;

import java.util.ArrayList;
import java.util.HashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;

/**
 * Tree editor for the configured spell array stored on an
 * {@code ArrayConfiguratorItem}. Edits are local until the screen closes, at
 * which point the whole tree is submitted back to the server.
 */
public final class SpellArrayEditorScreen extends Screen {
    private static final UiLayout UI_LAYOUT = UiLayout.load("spell_array_editor");
    private static final UiKey<Button> ROOT_MINUS = UiKey.button("root_minus");
    private static final UiKey<Button> ROOT_PLUS = UiKey.button("root_plus");
    private static final UiKey<Button> ADD_RUNE = UiKey.button("add_rune");
    private static final UiKey<Button> ADD_GROUP = UiKey.button("add_group");
    private static final UiKey<Button> MOVE_UP = UiKey.button("move_up");
    private static final UiKey<Button> MOVE_DOWN = UiKey.button("move_down");
    private static final UiKey<Button> REMOVE = UiKey.button("remove");
    private static final UiKey<Button> ROTATE = UiKey.button("rotate");
    private static final UiKey<Button> SIZE_MINUS = UiKey.button("size_minus");
    private static final UiKey<Button> SIZE_PLUS = UiKey.button("size_plus");
    private static final UiKey<Button> DONE = UiKey.button("done");

    private static final int ROW_HEIGHT = 12;
    private static final int PICKER_ROW_HEIGHT = 12;
    private static final int INDENT_PER_DEPTH = 8;

    private final InteractionHand hand;
    private final int baseRevision;
    private final List<Symbol> pickerSymbols = new ArrayList<>();
    private final Map<ResourceLocation, Integer> symbolColors = new HashMap<>();
    private final List<Row> rows = new ArrayList<>();

    private double rootSize;
    private List<SpellArrayNodeSpec> rootChildren;
    private List<Integer> selection = List.of();
    private int treeScroll;
    private int pickerScroll;
    private boolean pickerOpen;
    private boolean changed;
    private boolean sessionSubmitted;
    private ScreenUiLayout ui;
    private UiRect treeArea = new UiRect(0, 0, 1, 1);
    private UiRect pickerArea = new UiRect(0, 0, 1, 1);

    private record Row(List<Integer> path, int depth, SpellArrayNodeSpec node) {}

    public SpellArrayEditorScreen(InteractionHand hand,
                                  int baseRevision,
                                  SpellArrayConfig config) {
        super(Component.translatable("screen.gyromancy.array_configurator"));
        this.hand = hand;
        this.baseRevision = baseRevision;
        this.rootSize = config.rootSize();
        this.rootChildren = config.children();
        for (Symbol symbol : ModSymbols.symbols()) {
            if (symbol.role() == SymbolRole.OUTER_CIRCLE) continue;
            pickerSymbols.add(symbol);
            symbolColors.put(symbol.id(), symbol.glyphColor());
        }
    }

    @Override
    protected void init() {
        ui = new ScreenUiLayout(this, "spell_array_editor");
        addRenderableWidget(ui.addButton(ROOT_MINUS,
                button -> adjustRootSize(-SpellArrayConfig.ROOT_SIZE_STEP)));
        addRenderableWidget(ui.addButton(ROOT_PLUS,
                button -> adjustRootSize(SpellArrayConfig.ROOT_SIZE_STEP)));
        addRenderableWidget(ui.addButton(ADD_RUNE, button -> pickerOpen = true));
        addRenderableWidget(ui.addButton(ADD_GROUP,
                button -> insertNode(new SpellArrayNodeSpec.Group(List.of()))));
        addRenderableWidget(ui.addButton(MOVE_UP, button -> moveSelected(-1)));
        addRenderableWidget(ui.addButton(MOVE_DOWN, button -> moveSelected(1)));
        addRenderableWidget(ui.addButton(REMOVE, button -> removeSelected()));
        addRenderableWidget(ui.addButton(ROTATE, button -> rotateSelected()));
        addRenderableWidget(ui.addButton(SIZE_MINUS,
                button -> adjustSelectedSize(-1.0)));
        addRenderableWidget(ui.addButton(SIZE_PLUS,
                button -> adjustSelectedSize(1.0)));
        addRenderableWidget(ui.addButton(DONE, button -> onClose()));
        treeArea = ui.bounds("tree.area");
        pickerArea = ui.bounds("picker.area");
        rebuildRows();
        updateButtons();
    }

    @Override
    public void render(GuiGraphics graphics, int mouseX, int mouseY, float partialTick) {
        super.render(graphics, mouseX, mouseY, partialTick);
        renderLabels(graphics);
        if (pickerOpen) {
            renderPicker(graphics);
        } else {
            renderTree(graphics);
        }
    }

    private void renderLabels(GuiGraphics graphics) {
        UiRect titleBounds = ui.bounds("title");
        graphics.drawCenteredString(font, title,
                titleBounds.x() + titleBounds.width() / 2, titleBounds.y(), 0xFFFFFFFF);

        UiRect rootBounds = ui.bounds("root_size");
        graphics.drawCenteredString(font,
                Component.translatable("screen.gyromancy.array_configurator.root_size",
                        formatSize(rootSize)),
                rootBounds.x() + rootBounds.width() / 2, rootBounds.y(), 0xFFE8E8E8);

        UiRect treeTitle = ui.bounds("tree.title");
        graphics.drawString(font,
                Component.translatable(pickerOpen
                        ? "screen.gyromancy.array_configurator.picker_title"
                        : "screen.gyromancy.array_configurator.tree_title"),
                treeTitle.x(), treeTitle.y(), 0xFFBFBFBF);

        UiRect hint = ui.bounds("hint");
        graphics.drawString(font,
                Component.translatable("screen.gyromancy.array_configurator.hint"),
                hint.x(), hint.y(), 0xFF909090);
    }

    private void renderTree(GuiGraphics graphics) {
        graphics.fill(treeArea.x(), treeArea.y(),
                treeArea.right(), treeArea.bottom(), 0xC0101018);
        if (rows.isEmpty()) {
            graphics.drawString(font,
                    Component.translatable("screen.gyromancy.array_configurator.no_nodes"),
                    treeArea.x() + 4, treeArea.y() + 4, 0xFF808080);
            return;
        }
        graphics.enableScissor(treeArea.x(), treeArea.y(),
                treeArea.right(), treeArea.bottom());
        int visibleRows = visibleRows(treeArea);
        for (int line = 0; line < visibleRows; line++) {
            int index = treeScroll + line;
            if (index >= rows.size()) break;
            Row row = rows.get(index);
            int y = treeArea.y() + line * ROW_HEIGHT;
            boolean selected = row.path().equals(selection);
            if (selected) {
                graphics.fill(treeArea.x(), y - 1,
                        treeArea.right(), y + ROW_HEIGHT - 2, 0x8040A0FF);
            }
            int x = treeArea.x() + 3 + row.depth() * INDENT_PER_DEPTH;
            graphics.drawString(font, rowLabel(row), x, y + 1, rowColor(row, selected), false);
        }
        graphics.disableScissor();
    }

    private void renderPicker(GuiGraphics graphics) {
        graphics.fill(pickerArea.x(), pickerArea.y(),
                pickerArea.right(), pickerArea.bottom(), 0xE0181824);
        graphics.enableScissor(pickerArea.x(), pickerArea.y(),
                pickerArea.right(), pickerArea.bottom());
        int visibleRows = visibleRows(pickerArea);
        for (int line = 0; line < visibleRows; line++) {
            int index = pickerScroll + line;
            if (index >= pickerSymbols.size()) break;
            Symbol symbol = pickerSymbols.get(index);
            int y = pickerArea.y() + line * PICKER_ROW_HEIGHT;
            int color = symbol.glyphColor() | 0xFF000000;
            graphics.fill(pickerArea.x() + 2, y + 2, pickerArea.x() + 10, y + 10, color);
            graphics.drawString(font, symbolName(symbol.id()),
                    pickerArea.x() + 14, y + 2, 0xFFE8E8E8, false);
        }
        graphics.disableScissor();
    }

    private Component rowLabel(Row row) {
        if (row.node() instanceof SpellArrayNodeSpec.Group group) {
            String size = group.hasExplicitSize()
                    ? formatSize(group.size())
                    : Component.translatable(
                            "screen.gyromancy.array_configurator.size_auto").getString();
            return Component.translatable(
                    "screen.gyromancy.array_configurator.group_row",
                    group.children().size(), size);
        }
        SpellArrayNodeSpec.Rune rune = (SpellArrayNodeSpec.Rune) row.node();
        return Component.literal(symbolName(rune.symbolId()).getString())
                .append(Component.literal(" " + arrowFor(rune.orientation())
                        + " " + formatSize(rune.size())));
    }

    private int rowColor(Row row, boolean selected) {
        if (selected) return 0xFFFFFFFF;
        if (row.node() instanceof SpellArrayNodeSpec.Group) return 0xFFB0B0C8;
        SpellArrayNodeSpec.Rune rune = (SpellArrayNodeSpec.Rune) row.node();
        Integer color = symbolColors.get(rune.symbolId());
        if (color == null || (color >>> 24) == 0) return 0xFFE8E8E8;
        return color | 0xFF000000;
    }

    @Override
    public boolean mouseClicked(double mouseX, double mouseY, int button) {
        if (pickerOpen) {
            if (inside(pickerArea, mouseX, mouseY)) {
                int index = pickerScroll + (int) ((mouseY - pickerArea.y()) / PICKER_ROW_HEIGHT);
                if (index >= 0 && index < pickerSymbols.size()) {
                    insertNode(new SpellArrayNodeSpec.Rune(
                            pickerSymbols.get(index).id(),
                            SpellArrayNodeSpec.Rune.DEFAULT_SIZE,
                            SpellSymbolOrientation.UP));
                }
                pickerOpen = false;
                return true;
            }
            if (button == 0) pickerOpen = false;
            return super.mouseClicked(mouseX, mouseY, button);
        }
        if (button == 0 && inside(treeArea, mouseX, mouseY)) {
            int index = treeScroll + (int) ((mouseY - treeArea.y()) / ROW_HEIGHT);
            if (index >= 0 && index < rows.size()) {
                selection = rows.get(index).path();
                updateButtons();
            }
            return true;
        }
        return super.mouseClicked(mouseX, mouseY, button);
    }

    @Override
    public boolean mouseScrolled(double mouseX, double mouseY,
                                 double scrollX, double scrollY) {
        double scroll = scrollY != 0.0 ? scrollY : -scrollX;
        if (scroll == 0.0) return super.mouseScrolled(mouseX, mouseY, scrollX, scrollY);
        int step = scroll > 0.0 ? -1 : 1;
        if (pickerOpen && inside(pickerArea, mouseX, mouseY)) {
            pickerScroll = Math.clamp(pickerScroll + step, 0,
                    Math.max(0, pickerSymbols.size() - visibleRows(pickerArea)));
            return true;
        }
        if (!pickerOpen && inside(treeArea, mouseX, mouseY)) {
            treeScroll = Math.clamp(treeScroll + step, 0,
                    Math.max(0, rows.size() - visibleRows(treeArea)));
            return true;
        }
        return super.mouseScrolled(mouseX, mouseY, scrollX, scrollY);
    }

    @Override
    public boolean keyPressed(int keyCode, int scanCode, int modifiers) {
        if (keyCode == GLFW.GLFW_KEY_DELETE) {
            removeSelected();
            return true;
        }
        return super.keyPressed(keyCode, scanCode, modifiers);
    }

    private void adjustRootSize(double delta) {
        double next = Math.clamp(rootSize + delta,
                SpellArrayConfig.MIN_ROOT_SIZE, SpellArrayConfig.MAX_ROOT_SIZE);
        if (next == rootSize) return;
        rootSize = next;
        changed = true;
        updateButtons();
    }

    private void adjustSelectedSize(double direction) {
        SpellArrayNodeSpec node = nodeAtOrNull(selection);
        if (node instanceof SpellArrayNodeSpec.Rune rune) {
            setNode(selection, rune.withSize(rune.size()
                    + direction * SpellArrayNodeSpec.Rune.SIZE_STEP));
            afterEdit();
            return;
        }
        if (node instanceof SpellArrayNodeSpec.Group group) {
            double current = group.hasExplicitSize()
                    ? group.size() : currentDerivedDiameter();
            setNode(selection, group.withSize(current
                    + direction * SpellArrayNodeSpec.Group.SIZE_STEP));
            afterEdit();
        }
    }

    /** Diameter the layout currently gives the selected sub-circle while it is on auto. */
    private double currentDerivedDiameter() {
        SpellArrayLayout.PlacedNode node = SpellArrayLayout.compute(
                new SpellArrayConfig(rootSize, rootChildren));
        for (int index : selection) {
            if (!(node instanceof SpellArrayLayout.PlacedGroup group)
                    || index < 0 || index >= group.children().size()) {
                return 0.0;
            }
            node = group.children().get(index);
        }
        return node instanceof SpellArrayLayout.PlacedGroup group
                ? group.radius() * 2.0 : 0.0;
    }

    private void rotateSelected() {
        SpellArrayNodeSpec node = nodeAtOrNull(selection);
        if (!(node instanceof SpellArrayNodeSpec.Rune rune)) return;
        setNode(selection, rune.withOrientation(rune.orientation().next()));
        afterEdit();
    }

    private void insertNode(SpellArrayNodeSpec node) {
        SpellArrayNodeSpec selected = nodeAtOrNull(selection);
        if (selected == null) {
            List<SpellArrayNodeSpec> next = new ArrayList<>(rootChildren);
            next.add(node);
            rootChildren = List.copyOf(next);
            selection = List.of(next.size() - 1);
        } else if (selected instanceof SpellArrayNodeSpec.Group group) {
            List<SpellArrayNodeSpec> next = new ArrayList<>(group.children());
            next.add(node);
            setNode(selection, group.withChildren(next));
            selection = appendedPath(selection, next.size() - 1);
        } else {
            List<Integer> parentPath = selection.subList(0, selection.size() - 1);
            List<SpellArrayNodeSpec> parentList = listAt(selection);
            int index = selection.get(selection.size() - 1);
            List<SpellArrayNodeSpec> next = new ArrayList<>(parentList);
            next.add(index + 1, node);
            replaceList(parentPath, next);
            selection = appendedPath(parentPath, index + 1);
        }
        afterEdit();
    }

    private void removeSelected() {
        if (selection.isEmpty()) return;
        List<Integer> parentPath = selection.subList(0, selection.size() - 1);
        List<SpellArrayNodeSpec> parentList = listAt(selection);
        int index = selection.get(selection.size() - 1);
        List<SpellArrayNodeSpec> next = new ArrayList<>(parentList);
        next.remove(index);
        replaceList(parentPath, next);
        selection = parentPath;
        afterEdit();
    }

    private void moveSelected(int delta) {
        if (selection.isEmpty()) return;
        List<Integer> parentPath = selection.subList(0, selection.size() - 1);
        List<SpellArrayNodeSpec> parentList = listAt(selection);
        int index = selection.get(selection.size() - 1);
        int target = index + delta;
        if (target < 0 || target >= parentList.size()) return;
        List<SpellArrayNodeSpec> next = new ArrayList<>(parentList);
        SpellArrayNodeSpec moved = next.remove(index);
        next.add(target, moved);
        replaceList(parentPath, next);
        selection = appendedPath(parentPath, target);
        afterEdit();
    }

    private SpellArrayNodeSpec nodeAtOrNull(List<Integer> path) {
        List<SpellArrayNodeSpec> list = rootChildren;
        SpellArrayNodeSpec node = null;
        for (int index : path) {
            if (index < 0 || index >= list.size()) return null;
            node = list.get(index);
            list = node.children();
        }
        return node;
    }

    private List<SpellArrayNodeSpec> listAt(List<Integer> path) {
        List<SpellArrayNodeSpec> list = rootChildren;
        for (int depth = 0; depth < path.size() - 1; depth++) {
            SpellArrayNodeSpec node = list.get(path.get(depth));
            list = node.children();
        }
        return list;
    }

    private void setNode(List<Integer> path, SpellArrayNodeSpec replacement) {
        if (path.isEmpty()) return;
        rootChildren = setRecursive(rootChildren, path, 0, replacement);
    }

    private static List<SpellArrayNodeSpec> setRecursive(List<SpellArrayNodeSpec> list,
                                                         List<Integer> path,
                                                         int depth,
                                                         SpellArrayNodeSpec replacement) {
        int index = path.get(depth);
        List<SpellArrayNodeSpec> copy = new ArrayList<>(list);
        if (depth == path.size() - 1) {
            copy.set(index, replacement);
            return List.copyOf(copy);
        }
        SpellArrayNodeSpec.Group group = (SpellArrayNodeSpec.Group) copy.get(index);
        copy.set(index, group.withChildren(
                setRecursive(group.children(), path, depth + 1, replacement)));
        return List.copyOf(copy);
    }

    private void replaceList(List<Integer> parentPath, List<SpellArrayNodeSpec> next) {
        if (parentPath.isEmpty()) {
            rootChildren = List.copyOf(next);
        } else if (nodeAtOrNull(parentPath) instanceof SpellArrayNodeSpec.Group group) {
            setNode(parentPath, group.withChildren(next));
        }
    }

    private void afterEdit() {
        rebuildRows();
        changed = true;
        updateButtons();
    }

    private void rebuildRows() {
        rows.clear();
        collectRows(rootChildren, List.of(), 0);
        int maxScroll = Math.max(0, rows.size() - visibleRows(treeArea));
        treeScroll = Math.clamp(treeScroll, 0, maxScroll);
    }

    private void collectRows(List<SpellArrayNodeSpec> nodes, List<Integer> parentPath, int depth) {
        for (int index = 0; index < nodes.size(); index++) {
            List<Integer> path = appendedPath(parentPath, index);
            SpellArrayNodeSpec node = nodes.get(index);
            rows.add(new Row(path, depth, node));
            if (node instanceof SpellArrayNodeSpec.Group group) {
                collectRows(group.children(), path, depth + 1);
            }
        }
    }

    private void updateButtons() {
        SpellArrayNodeSpec selected = nodeAtOrNull(selection);
        boolean hasSelection = !selection.isEmpty();
        Button moveUp = ui.require(MOVE_UP);
        Button moveDown = ui.require(MOVE_DOWN);
        Button remove = ui.require(REMOVE);
        Button rotate = ui.require(ROTATE);
        Button sizeMinus = ui.require(SIZE_MINUS);
        Button sizePlus = ui.require(SIZE_PLUS);
        ui.require(ROOT_MINUS).active = rootSize > SpellArrayConfig.MIN_ROOT_SIZE;
        ui.require(ROOT_PLUS).active = rootSize < SpellArrayConfig.MAX_ROOT_SIZE;
        moveUp.active = hasSelection && selection.getLast() > 0;
        moveDown.active = hasSelection && selection.getLast()
                < listAt(selection).size() - 1;
        remove.active = hasSelection;
        boolean runeSelected = selected instanceof SpellArrayNodeSpec.Rune;
        boolean groupSelected = selected instanceof SpellArrayNodeSpec.Group;
        rotate.active = runeSelected;
        if (runeSelected) {
            SpellArrayNodeSpec.Rune rune = (SpellArrayNodeSpec.Rune) selected;
            sizeMinus.active = rune.size() > SpellArrayNodeSpec.Rune.MIN_SIZE;
            sizePlus.active = rune.size() < SpellArrayNodeSpec.Rune.MAX_SIZE;
        } else if (groupSelected) {
            SpellArrayNodeSpec.Group group = (SpellArrayNodeSpec.Group) selected;
            sizeMinus.active = !group.hasExplicitSize()
                    || group.size() > SpellArrayNodeSpec.Group.MIN_SIZE;
            sizePlus.active = !group.hasExplicitSize()
                    || group.size() < SpellArrayNodeSpec.Group.MAX_SIZE;
        } else {
            sizeMinus.active = false;
            sizePlus.active = false;
        }
    }

    private static List<Integer> appendedPath(List<Integer> path, int last) {
        List<Integer> result = new ArrayList<>(path.size() + 1);
        result.addAll(path);
        result.add(last);
        return List.copyOf(result);
    }

    private static boolean inside(UiRect rect, double mouseX, double mouseY) {
        return mouseX >= rect.x() && mouseX < rect.right()
                && mouseY >= rect.y() && mouseY < rect.bottom();
    }

    private static int visibleRows(UiRect rect) {
        return Math.max(1, rect.height() / ROW_HEIGHT);
    }

    private static Component symbolName(ResourceLocation id) {
        return Component.translatable("symbol." + id.getNamespace() + "." + id.getPath());
    }

    private static String arrowFor(SpellSymbolOrientation orientation) {
        return switch (orientation) {
            case UP -> "\u2191";
            case DOWN -> "\u2193";
            case LEFT -> "\u2190";
            case RIGHT -> "\u2192";
        };
    }

    private static String formatSize(double value) {
        return String.format(Locale.ROOT, "%.2f", value);
    }

    @Override
    public void onClose() {
        finishSession();
        if (minecraft != null) minecraft.setScreen(null);
    }

    private void finishSession() {
        if (sessionSubmitted) return;
        sessionSubmitted = true;
        if (!changed || minecraft == null || minecraft.getConnection() == null) return;
        PacketDistributor.sendToServer(new SubmitSpellArrayConfigPacket(
                hand, baseRevision, new SpellArrayConfig(rootSize, rootChildren)));
    }

    @Override
    public boolean isPauseScreen() {
        return false;
    }
}
