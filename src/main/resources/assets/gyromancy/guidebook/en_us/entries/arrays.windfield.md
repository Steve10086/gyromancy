# Wind Field Log

A wind field is a fixed static field. It never moves with its array and vanishes the moment the array breaks.

Center requires both ${symbol.gyromancy.wind} and ${symbol.gyromancy.split} (20 ${unit.gyromancy.gyro} of Wind) plus at least one ${symbol.gyromancy.arrow} to set wind direction. Optionally accepts ${symbol.gyromancy.revert} to invert direction and a Shape sub-structure to bound its volume. Feeding a Momentum node into a wind field left the circle completely silent. Fields and projectiles clearly belong to separate lineages; earlier guesses about unifying them can be crossed out.

If the combined arrow vectors cancel to zero, the array fails. Total field energy is fixed, so larger shapes spread that push thinner across their volume; every entity inside receives a steady push along the wind direction.

When two wind fields overlap, the one with lower average energy dissipates; equal fields coexist. Any Wind-element projectile (such as a Tornado) entering the field is immediately dispersed. Recorded by Elias.
