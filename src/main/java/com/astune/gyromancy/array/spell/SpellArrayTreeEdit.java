package com.astune.gyromancy.array.spell;

import java.util.ArrayList;
import java.util.Collections;
import java.util.List;
import java.util.Optional;
import java.util.TreeSet;

public final class SpellArrayTreeEdit {
    private SpellArrayTreeEdit() {
    }

    public record DissolveResult(List<SpellArrayNodeSpec> roots, List<Integer> selection) {
    }

    public record GroupNodesResult(List<SpellArrayNodeSpec> roots, List<Integer> groupPath) {
    }

    private record GroupSelection(List<Integer> parentPath, List<Integer> indices) {
    }

    public static Optional<DissolveResult> dissolveGroup(List<SpellArrayNodeSpec> roots,
                                                         List<Integer> groupPath) {
        if (groupPath == null || groupPath.isEmpty()) return Optional.empty();
        if (!(nodeAt(roots, groupPath) instanceof SpellArrayNodeSpec.Group group)) {
            return Optional.empty();
        }
        List<Integer> parentPath = parentPath(groupPath);
        List<SpellArrayNodeSpec> parentList = listAt(roots, parentPath);
        if (parentList == null) return Optional.empty();
        int index = groupPath.getLast();
        if (index < 0 || index >= parentList.size()) return Optional.empty();

        List<SpellArrayNodeSpec> next = new ArrayList<>(parentList);
        next.remove(index);
        next.addAll(index, group.children());
        List<SpellArrayNodeSpec> nextRoots = replaceList(roots, parentPath, next);
        List<Integer> nextSelection = group.children().isEmpty()
                ? List.copyOf(parentPath) : appendedPath(parentPath, index);
        return Optional.of(new DissolveResult(nextRoots, nextSelection));
    }

    public static boolean canGroupNodes(List<SpellArrayNodeSpec> roots,
                                        List<List<Integer>> paths) {
        return groupSelection(roots, paths) != null;
    }

    public static Optional<GroupNodesResult> groupNodes(List<SpellArrayNodeSpec> roots,
                                                        List<List<Integer>> paths) {
        GroupSelection selected = groupSelection(roots, paths);
        if (selected == null) return Optional.empty();
        List<SpellArrayNodeSpec> parentList = listAt(roots, selected.parentPath());
        if (parentList == null) return Optional.empty();

        List<SpellArrayNodeSpec> children = new ArrayList<>(selected.indices().size());
        for (int index : selected.indices()) {
            children.add(parentList.get(index));
        }

        int insertIndex = selected.indices().getFirst();
        List<SpellArrayNodeSpec> next = new ArrayList<>(parentList);
        List<Integer> descending = new ArrayList<>(selected.indices());
        Collections.reverse(descending);
        for (int index : descending) {
            next.remove(index);
        }
        next.add(insertIndex, new SpellArrayNodeSpec.Group(children));
        List<SpellArrayNodeSpec> nextRoots = replaceList(roots, selected.parentPath(), next);
        return Optional.of(new GroupNodesResult(nextRoots,
                appendedPath(selected.parentPath(), insertIndex)));
    }

    private static GroupSelection groupSelection(List<SpellArrayNodeSpec> roots,
                                                 List<List<Integer>> paths) {
        if (paths == null || paths.size() < 2) return null;
        List<Integer> parentPath = parentPath(paths.getFirst());
        if (parentPath == null) return null;
        TreeSet<Integer> indices = new TreeSet<>();
        for (List<Integer> path : paths) {
            if (path == null || path.isEmpty()) return null;
            if (!parentPath(path).equals(parentPath)) return null;
            if (nodeAt(roots, path) == null) return null;
            indices.add(path.getLast());
        }
        if (indices.size() < 2) return null;
        return new GroupSelection(parentPath, List.copyOf(indices));
    }

    public static SpellArrayNodeSpec nodeAt(List<SpellArrayNodeSpec> roots,
                                           List<Integer> path) {
        if (path == null || path.isEmpty()) return null;
        List<SpellArrayNodeSpec> list = roots;
        SpellArrayNodeSpec node = null;
        for (int index : path) {
            if (list == null || index < 0 || index >= list.size()) return null;
            node = list.get(index);
            list = node.children();
        }
        return node;
    }

    private static List<SpellArrayNodeSpec> listAt(List<SpellArrayNodeSpec> roots,
                                                   List<Integer> path) {
        List<SpellArrayNodeSpec> list = roots;
        for (int index : path) {
            if (list == null || index < 0 || index >= list.size()) return null;
            list = list.get(index).children();
        }
        return list;
    }

    private static List<Integer> parentPath(List<Integer> path) {
        if (path == null || path.isEmpty()) return null;
        return List.copyOf(path.subList(0, path.size() - 1));
    }

    private static List<Integer> appendedPath(List<Integer> parentPath, int last) {
        List<Integer> result = new ArrayList<>(parentPath.size() + 1);
        result.addAll(parentPath);
        result.add(last);
        return List.copyOf(result);
    }

    private static List<SpellArrayNodeSpec> replaceList(List<SpellArrayNodeSpec> roots,
                                                        List<Integer> parentPath,
                                                        List<SpellArrayNodeSpec> next) {
        if (parentPath.isEmpty()) return List.copyOf(next);
        if (!(nodeAt(roots, parentPath) instanceof SpellArrayNodeSpec.Group group)) {
            return roots;
        }
        return setRecursive(roots, parentPath, 0, group.withChildren(next));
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
}
