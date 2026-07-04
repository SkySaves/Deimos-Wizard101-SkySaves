# Playstyles

This folder contains optional combat playstyle profiles that can be imported from the Deimos Playstyles tab.

## Myth Level 12 Questing

`Myth Level 12 Questing.txt` is an early-game Myth profile for questing before Humongofrog and Orthrus. It uses a small, conservative priority list:

- Try Mythblade on round 1 when the first enemy is not already low health.
- Hit with Troll, Cyclops, then Blood Bat, using a Sun damage enchant if one is available.
- Keep hitting in later rounds rather than setting up complex minion or utility logic.
- Fall back to any available damage spell only after the named early Myth hits fail.

The profile does not modify your deck. For best results, keep the in-game deck small and do not pack extra pet, treasure, or off-school attacks unless you want the final `any<damage>` fallback to consider them.

Profile-scoped questing options are declared as comments at the top of the file:

- `scan_nearby_side_quests: true` checks a small radius for nearby, non-combat NPCs before quest movement, accepts available dialogue, and switches to a local accepted side quest when the game exposes a quest-helper goal in the current zone.
- `health_wisp_threshold: 0.80` looks for a nearby safe health wisp when the wizard is at or below 80% health.
- Side-quest scanning uses cooldowns and a visited-NPC cache so the bot does not repeatedly talk to the same NPC.
- The `Side Questing` hotkey can be enabled from the Hotkeys tab for the same scan/accept/prioritize behavior outside this profile.
- If an active side quest fails to progress or has no quest-helper marker for repeated loops, it is skipped for 30 minutes and the bot switches to the next local side quest or back to a main quest.
- The scanner can accept nearby optional quest dialogue, but the client API does not expose a reliable "this NPC offers a quest" flag before talking to the NPC.

## Mirror Lake Duo Farm

`Mirror Lake Duo Farm.txt` is a combined two-client combat setup:

- p1 uses `Mirror Lake Balance Support` and targets the sole ally as the Storm hitter.
- p2 uses `Mirror Lake Storm Hitter`, applies Storm Prism to Storm enemies, and only casts an AoE after every enemy passes a detailed lethal-damage check.
- Potent/Sharpened stacking is checked with base spell and enchantment template IDs where readable.
- Feint is never cast without a living boss target.

The two individual profile files are also available for separate import. The complete route is in `bots/Mirror Lake Duo Farm.txt`.

## Waterworks Duo Farm

`Storm Death Duo Combat.txt` is a reusable two-client combat style for harder fights:

- p1 is Storm hitter and p2 is Death support.
- Storm performs kill checks before setup, assumes criticals in detailed damage math, and uses bounded progress AoEs to avoid endless pass loops.
- Death supports with boss-only Feints, Elemental Blade support, and safe utility instead of planned hitting.
- Route-specific cheats are optional policy data. Without a route policy, the style uses normal safe combat behavior.

`Death Questing Storm Carry Combat.txt` is the reversed reusable setup:

- p1 is the Death questing wizard/support.
- p2 is the Storm carry/hitter.
- Use this with p1 questing enabled and p2 carry-following p1.

`Death Life Questing Storm Carry Combat.txt` is the three-client version:

- p1 is Death questing/support.
- p2 is Storm hitter/carry.
- p3 is Life questing/support.
- Death and Life both target the Storm ally by school when multiple allies are in combat.
- Defeat-quest entry is ordered so the Storm hitter teleports/joins last where the questing route controls the pull.
- Storm holds AoE hits until at least relative round 1 and for one round after the enemy roster changes, so late-joining enemies are less likely to miss the hit.

Collect-object questing is conservative by default:

- Loaded memory entities can be scanned and matched to the current collect objective.
- Blind ring-scan movement and raw coordinate teleporting are disabled by default because they can clip through walls/floors.
- Advanced toggles exist if needed: `collect_object_blind_scan_enabled` and `collect_object_direct_teleport_enabled`.

`Waterworks Duo Farm.txt` is a separate two-client setup for Waterworks that opts into Waterworks route policy:

- p1 is the Storm route leader/hitter and uses detailed lethal AoE checks for Tempest and Storm Lord.
- p2 is the Death support, avoids unsafe single-target Luska traps, gates Sylster traps/blades by the estimated phase, and supports Storm instead of planned hitting.
- Storm only counts Death's same-turn support if the coordinator can prove Death resolves before Storm; Waterworks currently logs this as not counted because Storm enters first.
- The bounded route is `bots/Waterworks Duo Farm.txt`; start both clients at the Waterworks sigil in Crab Alley.
- Recovery uses nearby Waterworks health/mana wisps first and configured potion fallback without leaving or resetting the dungeon.

The combined profile defaults `waterworks_death_skip_minor_mobs` to `false`. The route uses the supplied legacy coordinates as a reference but replaces its unbounded waits with finite retries and clear stop logging.
