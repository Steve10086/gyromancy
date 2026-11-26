# Momentum Modifier

## Velocity and Acceleration

Momentum centers on a single ${symbol.gyromancy.motion} rune and applies broadly across projectiles and movable effects, supplying both initial velocity and sustained acceleration.

It accepts any number of ${symbol.gyromancy.arrow}, ${symbol.gyromancy.arrow_up}, and sub-structures from the [Vector Cluster](entries:vector:menu) as velocity inputs. ${symbol.gyromancy.arrow} contributes its tangential component perpendicular to the reference axis, while ${symbol.gyromancy.arrow_up} and vector sub-structures add directly. All velocity inputs combine at creation and stack onto a projectile's own arrow velocity.

A circle may also enclose at most one nested Momentum sub-structure to serve as continuous acceleration. Adding ${symbol.gyromancy.loop} to that nested Momentum recalculates acceleration dynamically against the host's live facing and velocity; without ${symbol.gyromancy.loop}, it samples once at creation and applies that constant vector thereafter.

Optionally add at most one ${symbol.gyromancy.drain} rune to continuously rotate the resulting velocity and acceleration around the reference axis, at a speed proportional to the length of ${symbol.gyromancy.drain}. Cassius.

<!-- page -->

## A Scrap of Paper

(Momentum accepts arbitrarily nested combinations from the [Vector Cluster](entries:vector:menu). Adding ${symbol.gyromancy.loop} to a nested acceleration Momentum makes its acceleration update continuously.)

<!-- page -->

## ??

:::image gyromancy:textures/guide/wireless_1.png width=100 height=50
:::
<!-- [Caption: Wireless publisher layout with Space rune, Secret Texts, and a source outer circle] -->

:::image gyromancy:textures/guide/wireless_2.png width=100 height=50
:::
<!-- [Caption: Wireless receiver layout with Space rune and matching Secret Texts, without a source circle] -->
