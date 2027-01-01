package com.astune.gyromancy.client;

import com.astune.gyromancy.Gyromancy;
import com.astune.gyromancy.client.entity.FireballRenderer;
import com.astune.gyromancy.client.entity.HugeFireballRenderer;
import com.astune.gyromancy.client.entity.ManaballRenderer;
import com.astune.gyromancy.client.entity.ElementBallRenderer;
import com.astune.gyromancy.client.entity.WaterBallRenderer;
import com.astune.gyromancy.client.entity.AggregationFieldRenderer;
import com.astune.gyromancy.client.entity.MagicFieldRenderer;
import com.astune.gyromancy.client.entity.WindFieldRenderer;
import com.astune.gyromancy.client.entity.LightSwordRenderer;
import com.astune.gyromancy.client.canvas.CanvasEntityRenderer;
import com.astune.gyromancy.client.canvas.CanvasTooltipComponent;
import com.astune.gyromancy.client.effect.CrystalBlockEntityRenderer;
import com.astune.gyromancy.client.item.WandClientItemExtensions;
import com.astune.gyromancy.client.glyph.GlyphImageProvider;
import com.astune.gyromancy.client.glyph.GlyphRenderer;
import com.astune.gyromancy.client.guide.AutoLayoutPageComponent;
import com.astune.gyromancy.client.guide.GuideLinkFormatter;
import com.astune.gyromancy.client.guide.MarkdownPageComponent;
import com.astune.gyromancy.client.particle.ElementConcentrationParticle;
import com.astune.gyromancy.item.CompassItem;
import com.astune.gyromancy.canvas.CanvasTooltipImage;
import com.astune.gyromancy.registry.ModBlockEntities;
import com.astune.gyromancy.registry.ModEntities;
import com.astune.gyromancy.registry.ModItems;
import com.astune.gyromancy.registry.ModMenus;
import com.astune.gyromancy.registry.ModParticles;
import com.astune.gyromancy.client.wand.WandScreen;
import com.astune.gyromancy.client.wand.CreativeWandScreen;
import com.astune.gyromancy.client.canvas.RuneCarvingScreen;
import com.astune.gyromancy.api.ink.InkType;
import com.astune.gyromancy.item.InkBottleItem;
import com.astune.painter.api.imageProvider.CanvasImageProviderRegistry;
import com.astune.painter.api.render.CanvasRendererRegistry;
import net.neoforged.api.distmarker.Dist;
import net.neoforged.bus.api.SubscribeEvent;
import net.neoforged.neoforge.client.event.EntityRenderersEvent;
import net.neoforged.neoforge.client.event.ModelEvent;
import net.neoforged.neoforge.client.event.RegisterColorHandlersEvent;
import net.neoforged.neoforge.client.extensions.common.RegisterClientExtensionsEvent;
import net.neoforged.fml.common.EventBusSubscriber;
import net.neoforged.fml.event.lifecycle.FMLClientSetupEvent;
import net.neoforged.neoforge.client.event.RegisterMenuScreensEvent;
import net.neoforged.neoforge.client.event.RegisterClientTooltipComponentFactoriesEvent;
import net.neoforged.neoforge.client.event.RegisterParticleProvidersEvent;
import net.neoforged.neoforge.event.entity.player.ItemTooltipEvent;
import net.minecraft.client.renderer.item.ItemProperties;
import net.minecraft.resources.ResourceLocation;
import net.favouriteless.modopedia.api.registries.client.PageComponentRegistry;
import net.favouriteless.modopedia.api.registries.client.TextFormatterRegistry;

@EventBusSubscriber(modid = Gyromancy.MODID, value = Dist.CLIENT)
public final class ClientSetup {

    private static final ResourceLocation TORNADO_FX =
            ResourceLocation.fromNamespaceAndPath(Gyromancy.MODID, "wind_tornado");

    private ClientSetup() {}

    @SubscribeEvent
    static void onClientSetup(FMLClientSetupEvent event) {
        // Text formatters are consumed while Modopedia parses native JSON
        // pages. Register the guide link formatter before the deferred work
        // below so static menu pages cannot be initialized without it.
        TextFormatterRegistry.get().register(new GuideLinkFormatter());
        event.enqueueWork(() -> {
            CanvasImageProviderRegistry.register(GlyphImageProvider.INSTANCE, 2);
            CanvasRendererRegistry.registerPixelRenderer(GlyphRenderer.INSTANCE, 2);
            PageComponentRegistry.get().register(
                    ResourceLocation.fromNamespaceAndPath(Gyromancy.MODID, "auto_layout"),
                    AutoLayoutPageComponent::new);
            PageComponentRegistry.get().register(
                    ResourceLocation.fromNamespaceAndPath(Gyromancy.MODID, "markdown"),
                    MarkdownPageComponent::new);
            ItemProperties.register(
                    ModItems.COMPASS.get(),
                    ResourceLocation.fromNamespaceAndPath(Gyromancy.MODID, "stored_pen"),
                    (stack, level, entity, seed) -> CompassItem.hasStoredPen(stack) ? 1.0F : 0.0F);
            ItemProperties.register(
                    ModItems.INK_BOTTLE.get(),
                    ResourceLocation.fromNamespaceAndPath(Gyromancy.MODID, "ink"),
                    (stack, level, entity, seed) -> InkBottleItem.inkStyleId(stack));
            Gyromancy.LOGGER.info("[Gyromancy] Glyph render pipeline registered");
        });
    }

    @SubscribeEvent
    static void registerClientExtensions(RegisterClientExtensionsEvent event) {
        event.registerItem(WandClientItemExtensions.INSTANCE, ModItems.WAND.get());
        event.registerItem(WandClientItemExtensions.INSTANCE, ModItems.MANA_WAND.get());
        event.registerItem(WandClientItemExtensions.INSTANCE, ModItems.CREATIVE_WAND.get());
    }

    @SubscribeEvent
    static void registerClientTooltipComponents(
            RegisterClientTooltipComponentFactoriesEvent event) {
        event.register(CanvasTooltipImage.class, CanvasTooltipComponent::new);
    }

    @SubscribeEvent
    static void onItemTooltip(ItemTooltipEvent event) {
        net.minecraft.world.item.ItemStack stack = event.getItemStack();
        if (com.astune.gyromancy.api.canvas.CarvingSupport.isSupportedVanillaEquipment(stack)) {
            com.astune.gyromancy.item.CarvingMaterials.appendCarvingTooltip(stack, event.getToolTip());
        }
    }

    private static boolean wasWindBootsThrusting;
    private static boolean wasJumpPressed;
    private static long lastWindWhirlwindMs;
    private static long lastWaterSlashMs;

    @SubscribeEvent
    static void onClientLoggingOut(net.neoforged.neoforge.client.event.ClientPlayerNetworkEvent.LoggingOut event) {
        wasWindBootsThrusting = false;
        wasJumpPressed = false;
        WindBootsPose.clearAll();
    }

    @SubscribeEvent
    static void onClientTick(net.neoforged.neoforge.client.event.ClientTickEvent.Post event) {
        net.minecraft.client.player.LocalPlayer player = net.minecraft.client.Minecraft.getInstance().player;
        if (player != null) {
            boolean jumpNow = player.input.jumping;
            if (jumpNow && !wasJumpPressed && canTriggerWindBootsVfx(player)) {
                long now = System.currentTimeMillis();
                if (now - lastWindWhirlwindMs >= 220L) {
                    lastWindWhirlwindMs = now;
                    com.astune.gyromancy.client.effect.ToolPixelVfxRenderer.spawnWindWhirlwind(
                            player.position(), player.getLookAngle());
                }
            }
            wasJumpPressed = jumpNow;
        } else {
            wasJumpPressed = false;
        }

        boolean thrusting = player != null && applyWindBootsThrust(player);
        float lean = thrusting ? player.getXRot() : 0.0F;
        WindBootsPose.setLocal(thrusting, lean);
        if (wasWindBootsThrusting && !thrusting && player != null) {
            net.neoforged.neoforge.network.PacketDistributor.sendToServer(
                    new com.astune.gyromancy.network.WindBootsThrustPacket(false, 0.0F));
        }
        wasWindBootsThrusting = thrusting;
    }

    private static boolean canTriggerWindBootsVfx(net.minecraft.client.player.LocalPlayer player) {
        if (player.isSpectator() || player.getAbilities().flying || player.isFallFlying() || player.isPassenger()) {
            return false;
        }
        net.minecraft.world.item.ItemStack boots = player.getItemBySlot(net.minecraft.world.entity.EquipmentSlot.FEET);
        return boots.getItem() instanceof com.astune.gyromancy.item.WindBootsItem
                && com.astune.gyromancy.item.WindBootsItem.getEnergy(boots) > 0;
    }

    @SubscribeEvent
    static void onWaterSwordLeftClickEmpty(net.neoforged.neoforge.event.entity.player.PlayerInteractEvent.LeftClickEmpty event) {
        trySpawnLocalWaterRainSlash(event.getEntity());
    }

    @SubscribeEvent
    static void onWaterSwordLeftClickBlock(net.neoforged.neoforge.event.entity.player.PlayerInteractEvent.LeftClickBlock event) {
        if (event.getLevel().isClientSide()) {
            trySpawnLocalWaterRainSlash(event.getEntity());
        }
    }

    @SubscribeEvent
    static void onWaterSwordAttackEntity(net.neoforged.neoforge.event.entity.player.AttackEntityEvent event) {
        if (event.getEntity().level().isClientSide()) {
            trySpawnLocalWaterRainSlash(event.getEntity());
        }
    }

    private static void trySpawnLocalWaterRainSlash(net.minecraft.world.entity.player.Player player) {
        if (player == null || player != net.minecraft.client.Minecraft.getInstance().player) return;
        if (!(player.getMainHandItem().getItem() instanceof com.astune.gyromancy.item.WaterSwordItem)) return;
        if (!com.astune.gyromancy.item.WaterSwordItem.isRainingForVfx(player.level(), player.blockPosition())) return;
        long now = System.currentTimeMillis();
        if (now - lastWaterSlashMs < 180L) return;
        lastWaterSlashMs = now;
        com.astune.gyromancy.client.effect.ToolPixelVfxRenderer.spawnWaterRainSlash(
                player.getEyePosition().add(0.0, -0.55, 0.0), player.getLookAngle());
    }

    /** Client-predicted Wind Boots thrust; returns true when thrust was applied this tick. */
    private static boolean applyWindBootsThrust(net.minecraft.client.player.LocalPlayer player) {
        if (player.isSpectator()) return false;
        net.minecraft.world.item.ItemStack boots = player.getItemBySlot(net.minecraft.world.entity.EquipmentSlot.FEET);
        if (!(boots.getItem() instanceof com.astune.gyromancy.item.WindBootsItem)) return false;
        if (!player.input.jumping || player.onGround()
                || player.getAbilities().flying || player.isFallFlying() || player.isPassenger()) {
            return false;
        }
        if (com.astune.gyromancy.item.WindBootsItem.getEnergy(boots) <= 0) return false;

        net.minecraft.world.phys.Vec3 nextVelocity = com.astune.gyromancy.item.WindBootsItem.applyThrust(
                player.getDeltaMovement(), player.getUpVector(1.0F));
        player.setDeltaMovement(nextVelocity);
        net.neoforged.neoforge.network.PacketDistributor.sendToServer(
                new com.astune.gyromancy.network.WindBootsThrustPacket(true, player.getXRot()));
        return true;
    }

    @SubscribeEvent
    static void registerItemColors(RegisterColorHandlersEvent.Item event) {
        event.register((stack, tintIndex) -> {
            if (tintIndex != 0 || !InkBottleItem.hasInk(stack)) {
                return -1;
            }
            InkType ink = InkBottleItem.resolveInk(stack);
            if (ink == null) {
                return -1;
            }
            int tint = ink.getOverlayTint();
            return (tint | 0xFF000000) == 0xFFFFFFFF ? -1 : tint;
        }, ModItems.INK_BOTTLE.get());
    }

    @SubscribeEvent
    static void registerEntityRenderers(EntityRenderersEvent.RegisterRenderers event) {
        event.registerEntityRenderer(ModEntities.FIREBALL.get(), FireballRenderer::new);
        event.registerEntityRenderer(ModEntities.HUGE_FIREBALL.get(), HugeFireballRenderer::new);
        event.registerEntityRenderer(ModEntities.ILLUMINATION.get(),
                context -> new ElementBallRenderer<>(context, "luminate", 0xFFFFFFFF));
        event.registerEntityRenderer(ModEntities.MANABALL.get(), ManaballRenderer::new);
        event.registerEntityRenderer(ModEntities.WATER_BALL.get(), WaterBallRenderer::new);
        event.registerEntityRenderer(ModEntities.ICE_BALL.get(), context -> new ElementBallRenderer<>(context, "frozen_core", 0xFFD8F4FF));
        event.registerEntityRenderer(ModEntities.DRY_BALL.get(), context -> new ElementBallRenderer<>(context, "mana_ball", 0xFFD8B36A));
        event.registerEntityRenderer(ModEntities.TORNADO_BALL.get(), context ->
                new ElementBallRenderer<>(context, TORNADO_FX, 0xFFB8F8FF));
        event.registerEntityRenderer(ModEntities.WIND_FIELD.get(), WindFieldRenderer::new);
        event.registerEntityRenderer(ModEntities.AGGREGATION_FIELD.get(), AggregationFieldRenderer::new);
        event.registerEntityRenderer(ModEntities.MANA_FIELD.get(),
                ctx -> new MagicFieldRenderer<>(ctx, "surrounding_mana"));
        event.registerEntityRenderer(ModEntities.LIGHT_SWORD.get(), LightSwordRenderer::new);
        event.registerEntityRenderer(ModEntities.CANVAS.get(), CanvasEntityRenderer::new);
        event.registerEntityRenderer(ModEntities.CANVAS_PROJECTION.get(), CanvasEntityRenderer::new);
        event.registerEntityRenderer(ModEntities.WAND_PROJECTION.get(), CanvasEntityRenderer::new);
        event.registerBlockEntityRenderer(ModBlockEntities.CRYSTAL.get(),
                CrystalBlockEntityRenderer::new);
    }

    @SubscribeEvent
    static void addPlayerLayers(EntityRenderersEvent.AddLayers event) {
        for (net.minecraft.client.resources.PlayerSkin.Model skin : event.getSkins()) {
            net.minecraft.client.renderer.entity.player.PlayerRenderer renderer = event.getSkin(skin);
            if (renderer != null) {
                renderer.addLayer(new com.astune.gyromancy.client.effect.WindBootsBreezeLayer(renderer));
            }
        }
    }

    @SubscribeEvent
    static void registerAdditionalModels(ModelEvent.RegisterAdditional event) {
        event.register(CanvasEntityRenderer.collapsedModel());
    }

    @SubscribeEvent
    static void registerMenuScreens(RegisterMenuScreensEvent event) {
        event.register(ModMenus.WAND.get(), WandScreen::new);
        event.register(ModMenus.CREATIVE_WAND.get(), CreativeWandScreen::new);
        event.register(ModMenus.RUNE_CARVING.get(), RuneCarvingScreen::new);
    }

    @SubscribeEvent
    static void registerParticleProviders(RegisterParticleProvidersEvent event) {
        event.registerSpriteSet(ModParticles.ELEMENT_CONCENTRATION.get(),
                ElementConcentrationParticle.Provider::new);
    }
}
