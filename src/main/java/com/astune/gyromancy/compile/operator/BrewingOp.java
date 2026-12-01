package com.astune.gyromancy.compile.operator;

import com.astune.gyromancy.Gyromancy;
import com.astune.gyromancy.api.element.ElementType;
import com.astune.gyromancy.element.ElementStorageManager;
import com.astune.gyromancy.entity.ball.BrewingRoutePlanner;
import com.astune.gyromancy.entity.ball.WaterBallEntity;
import com.astune.gyromancy.recipe.SmeltRecipe;
import com.astune.gyromancy.recipe.WaterBrewingRecipe;
import com.astune.gyromancy.registry.ModRecipes;
import com.astune.gyromancy.util.MagicBallGeometry;
import com.mojang.serialization.Codec;
import net.minecraft.core.BlockPos;
import net.minecraft.core.component.DataComponents;
import net.minecraft.core.particles.ParticleTypes;
import net.minecraft.network.protocol.game.ClientboundLevelParticlesPacket;
import net.minecraft.resources.ResourceLocation;
import net.minecraft.server.level.ServerLevel;
import net.minecraft.world.effect.MobEffectInstance;
import net.minecraft.world.entity.Entity;
import net.minecraft.world.entity.item.ItemEntity;
import net.minecraft.world.item.ItemStack;
import net.minecraft.world.item.Items;
import net.minecraft.world.item.alchemy.PotionBrewing;
import net.minecraft.world.item.alchemy.PotionContents;
import net.minecraft.world.item.alchemy.Potions;
import net.minecraft.world.item.crafting.Ingredient;
import net.minecraft.world.item.crafting.RecipeHolder;
import net.minecraft.world.phys.Vec3;

import java.util.ArrayList;
import java.util.Comparator;
import java.util.EnumMap;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Optional;
import java.util.UUID;
import java.util.function.ToDoubleFunction;

public final class BrewingOp extends OnEntityTickOp {
    public static final ResourceLocation ID = ResourceLocation.fromNamespaceAndPath(Gyromancy.MODID, "brewing");
    public static final Codec<BrewingOp> CODEC = Codec.unit(BrewingOp::new);
    private static final int EFFECT_INTERVAL = 10;
    private static final int BREWING_TIME = PotionBrewing.BREWING_TIME_SECONDS * 20;
    private static final int MAX_BREWING_ROUTE_LENGTH = 4;
    private static final int MISSING_ITEM_GRACE_TICKS = 20;
    private BrewTask brewTask;

    @Override
    public ResourceLocation typeId() {
        return ID;
    }

    @Override
    protected Codec<BrewingOp> codec() {
        return CODEC;
    }

    @Override
    public void onEntityTick(EntityTickContext ctx) {
        if (!(ctx.level() instanceof ServerLevel server)) return;
        double radius = ctx.targetSize() / 2.0;
        ToDoubleFunction<ElementType> elementLevels = elementLevelLookup(ctx, radius);

        if (brewTask == null) {
            if (ctx.tickCount() % EFFECT_INTERVAL == 0) tryStartBrewing(ctx, elementLevels);
            return;
        }

        if (!SmeltRecipe.ElementRange.matchesAll(brewTask.elementRanges(), elementLevels)
                || !brewTask.matchesPotionState(currentPotionState(ctx))) {
            brewTask = null;
            return;
        }

        List<ItemEntity> ingredientEntities = new ArrayList<>();
        for (int i = 0; i < brewTask.ingredients().size(); i++) {
            ConsumedIngredient req = brewTask.ingredients().get(i);
            Entity entity = server.getEntity(req.entityId());
            if (!(entity instanceof ItemEntity item) || !item.isAlive()) {
                int missingTicks = brewTask.missingTicks() + 1;
                brewTask = missingTicks > MISSING_ITEM_GRACE_TICKS ? null : brewTask.withMissingTicks(missingTicks);
                return;
            }
            if (!MagicBallGeometry.inSphere(ctx.position(), item.position(), radius)
                    || item.getItem().getCount() < req.count()
                    || !ItemStack.isSameItemSameComponents(item.getItem(), req.expected())) {
                brewTask = null;
                return;
            }
            ingredientEntities.add(item);
        }
        spawnBrewingParticles(ctx, server, ingredientEntities);

        int remaining = brewTask.remainingTicks() - 1;
        if (remaining > 0) {
            brewTask = brewTask.withProgress(remaining);
            return;
        }

        for (int i = 0; i < ingredientEntities.size(); i++) {
            consumeIngredient(ingredientEntities.get(i), brewTask.ingredients().get(i).count());
        }
        WaterBallEntity waterBall = ctx.owner() instanceof WaterBallEntity ball ? ball : null;
        if (waterBall != null && brewTask.consumePotionState()) {
            waterBall.clearPotionState();
        }
        for (ItemStack output : brewTask.results()) {
            if (output.isEmpty()) continue;
            if (waterBall != null
                    && WaterBallEntity.isAllowedPotion(output)
                    && WaterBallEntity.hasPotionEffect(output)) {
                waterBall.setPotionState(WaterBallEntity.toPotionState(output));
                continue;
            }
            var result = new ItemEntity(ctx.level(), ctx.position().x, ctx.position().y + radius,
                    ctx.position().z, output.copy());
            ctx.addFreshEntity(result);
        }
        brewTask = null;
    }

    private static ToDoubleFunction<ElementType> elementLevelLookup(EntityTickContext ctx, double radius) {
        Map<ElementType, Double> cache = new EnumMap<>(ElementType.class);
        List<BlockPos>[] spherePositions = new List[1];
        return element -> cache.computeIfAbsent(element, type -> {
            if (spherePositions[0] == null) {
                spherePositions[0] = BlockPos.betweenClosedStream(ctx.bounds())
                        .map(BlockPos::immutable)
                        .filter(p -> MagicBallGeometry.inSphere(ctx.position(), p.getCenter(), radius))
                        .toList();
            }
            if (spherePositions[0].isEmpty()) return 0.0;
            return (double) ElementStorageManager.INSTANCE.sum(ctx.level(), spherePositions[0], type)
                    / spherePositions[0].size();
        });
    }

    private static void spawnBrewingParticles(EntityTickContext ctx, ServerLevel level, List<ItemEntity> items) {
        if (ctx.tickCount() % 5 != 0) return;
        var players = level.players();
        if (players.isEmpty()) return;

        for (ItemEntity item : items) {
            Vec3 p = item.position();
            var packet = new ClientboundLevelParticlesPacket(
                    ParticleTypes.CLOUD, true, p.x, p.y + 0.35, p.z, 0.0f, 0.05f, 0.0f, 0.01f, 1);
            for (var player : players) player.connection.send(packet);
        }
    }

    private void tryStartBrewing(EntityTickContext ctx, ToDoubleFunction<ElementType> elementLevels) {
        List<ItemEntity> sphereItems = currentItemEntities(ctx);
        if (sphereItems.isEmpty()) return;

        // 1. Data-driven gyromancy:water_brewing recipes take priority.
        Optional<BrewTask> customTask = findCustomBrewTask(ctx, sphereItems, elementLevels);
        if (customTask.isPresent()) {
            brewTask = customTask.get();
            return;
        }

        // 2. Fall back to vanilla potion brewing route planner.
        List<BrewIngredient> ingredients = distinctBrewIngredients(sphereItems);
        ItemStack inputPotion = PotionContents.createItemStack(Items.POTION, Potions.WATER);
        findBrewRoute(ctx, inputPotion, ingredients).ifPresent(route -> {
            List<ConsumedIngredient> consumed = new ArrayList<>();
            for (int i = 0; i < route.ingredientIds().size(); i++) {
                consumed.add(new ConsumedIngredient(route.ingredientIds().get(i),
                        route.expectedIngredients().get(i), 1));
            }
            brewTask = new BrewTask(List.copyOf(consumed), List.of(route.result()),
                    List.of(), Optional.empty(), false, BREWING_TIME * consumed.size(), 0);
        });
    }

    private static ItemStack currentPotionState(EntityTickContext ctx) {
        return ctx.owner() instanceof WaterBallEntity ball ? ball.getPotionState() : ItemStack.EMPTY;
    }

    private static Optional<BrewTask> findCustomBrewTask(EntityTickContext ctx,
                                                         List<ItemEntity> sphereItems,
                                                         ToDoubleFunction<ElementType> elementLevels) {
        List<ItemStack> stacks = sphereItems.stream().map(ItemEntity::getItem).toList();
        ItemStack potionState = currentPotionState(ctx);
        List<WaterBrewingRecipe> recipes = ctx.level().getRecipeManager()
                .getAllRecipesFor(ModRecipes.WATER_BREWING_TYPE.get())
                .stream()
                .map(RecipeHolder::value)
                .toList();
        for (WaterBrewingRecipe recipe : recipes) {
            if (!recipe.matchesElements(elementLevels)) continue;
            if (!recipe.matchesPotionState(potionState)) continue;
            Optional<int[]> matchedSlots = recipe.matchSlots(stacks);
            if (matchedSlots.isEmpty()) continue;

            Map<Integer, Integer> countsBySlot = new LinkedHashMap<>();
            for (int slot : matchedSlots.get()) {
                countsBySlot.merge(slot, 1, Integer::sum);
            }
            List<ConsumedIngredient> consumed = new ArrayList<>(countsBySlot.size());
            for (var entry : countsBySlot.entrySet()) {
                ItemEntity entity = sphereItems.get(entry.getKey());
                consumed.add(new ConsumedIngredient(entity.getUUID(),
                        entity.getItem().copyWithCount(1), entry.getValue()));
            }
            return Optional.of(new BrewTask(List.copyOf(consumed), recipe.results(),
                    recipe.elementRanges(), recipe.requiredPotionState(), recipe.consumePotionState(),
                    recipe.brewingTime(), 0));
        }
        return Optional.empty();
    }

    private static List<ItemEntity> currentItemEntities(EntityTickContext ctx) {
        double radius = ctx.targetSize() / 2.0;
        return ctx.level().getEntitiesOfClass(ItemEntity.class, ctx.bounds().inflate(0.25), Entity::isAlive).stream()
                .filter(item -> !item.getItem().isEmpty()
                        && MagicBallGeometry.inSphere(ctx.position(), item.position(), radius))
                .sorted(Comparator.comparing(item -> item.getUUID().toString()))
                .toList();
    }

    private static List<BrewIngredient> distinctBrewIngredients(List<ItemEntity> sphereItems) {
        List<BrewIngredient> ingredients = new ArrayList<>();
        for (ItemEntity item : sphereItems) {
            ItemStack stack = item.getItem();
            boolean duplicate = ingredients.stream()
                    .anyMatch(existing -> ItemStack.isSameItemSameComponents(existing.stack(), stack));
            if (!stack.isEmpty() && !duplicate) {
                ingredients.add(new BrewIngredient(item.getUUID(), stack.copyWithCount(1)));
            }
        }
        return ingredients;
    }

    private static Optional<BrewRoute> findBrewRoute(EntityTickContext ctx, ItemStack currentPotion,
                                                     List<BrewIngredient> ingredients) {
        var route = BrewingRoutePlanner.findIngredientRoute(currentPotion.copyWithCount(1), ingredients,
                MAX_BREWING_ROUTE_LENGTH,
                (ingredient, potion) -> brewOutput(ctx, ingredient.stack(), potion),
                BrewingOp::isAllowedPotion,
                ItemStack::isSameItemSameComponents,
                BrewingOp::hasPotionEffect);
        if (route.isEmpty()) return Optional.empty();
        ItemStack output = currentPotion.copyWithCount(1);
        List<UUID> ids = new ArrayList<>();
        List<ItemStack> expected = new ArrayList<>();
        for (int index : route.get()) {
            BrewIngredient ingredient = ingredients.get(index);
            output = brewOutput(ctx, ingredient.stack(), output);
            ids.add(ingredient.id());
            expected.add(ingredient.stack().copyWithCount(1));
        }
        return Optional.of(new BrewRoute(List.copyOf(ids), List.copyOf(expected), output.copyWithCount(1)));
    }

    private static ItemStack brewOutput(EntityTickContext ctx, ItemStack ingredient, ItemStack inputPotion) {
        if (ingredient.is(Items.GLOWSTONE_DUST)
                || ingredient.is(Items.GUNPOWDER)
                || ingredient.is(Items.DRAGON_BREATH)) return ItemStack.EMPTY;
        ItemStack output = ctx.level().potionBrewing().mix(ingredient, inputPotion);
        return isAllowedPotion(output) ? output.copyWithCount(1) : ItemStack.EMPTY;
    }

    private static boolean isAllowedPotion(ItemStack stack) {
        if (!stack.is(Items.POTION)) return false;
        PotionContents contents = stack.get(DataComponents.POTION_CONTENTS);
        if (contents == null) return false;
        for (MobEffectInstance effect : contents.getAllEffects()) {
            if (effect.getAmplifier() > 0) return false;
        }
        return true;
    }

    private static boolean hasPotionEffect(ItemStack stack) {
        PotionContents contents = stack.get(DataComponents.POTION_CONTENTS);
        return contents != null && contents.hasEffects();
    }

    private static void consumeIngredient(ItemEntity entity, int amount) {
        ItemStack stack = entity.getItem();
        ItemStack remainder = stack.hasCraftingRemainingItem() ? stack.getCraftingRemainingItem() : ItemStack.EMPTY;
        int actual = Math.min(amount, stack.getCount());
        stack.shrink(actual);
        if (stack.isEmpty()) {
            if (remainder.isEmpty()) {
                entity.discard();
            } else {
                entity.setItem(remainder.copyWithCount(remainder.getCount() * actual));
            }
        } else {
            entity.setItem(stack);
            if (!remainder.isEmpty()) {
                entity.level().addFreshEntity(new ItemEntity(entity.level(), entity.getX(), entity.getY(), entity.getZ(),
                        remainder.copyWithCount(remainder.getCount() * actual)));
            }
        }
    }

    private record BrewIngredient(UUID id, ItemStack stack) {}
    private record BrewRoute(List<UUID> ingredientIds, List<ItemStack> expectedIngredients, ItemStack result) {}
    private record ConsumedIngredient(UUID entityId, ItemStack expected, int count) {}
    private record BrewTask(List<ConsumedIngredient> ingredients, List<ItemStack> results,
                            List<SmeltRecipe.ElementRange> elementRanges,
                            Optional<Ingredient> requiredPotionState,
                            boolean consumePotionState,
                            int remainingTicks, int missingTicks) {
        boolean matchesPotionState(ItemStack potionState) {
            if (requiredPotionState.isEmpty()) return true;
            if (potionState == null || potionState.isEmpty()) return false;
            return requiredPotionState.get().test(potionState);
        }

        BrewTask withProgress(int remainingTicks) {
            return new BrewTask(ingredients, results, elementRanges,
                    requiredPotionState, consumePotionState, remainingTicks, 0);
        }

        BrewTask withMissingTicks(int missingTicks) {
            return new BrewTask(ingredients, results, elementRanges,
                    requiredPotionState, consumePotionState, remainingTicks, missingTicks);
        }
    }
}
