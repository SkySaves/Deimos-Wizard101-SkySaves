import asyncio
import re
from typing import Any, Dict, List, Optional, Tuple

from loguru import logger
from wizwalker import Client
from wizwalker.extensions.wizsprinter.combat_backends.combat_api import PriorityLine, TargetType

from src.mirror_lake_combat import (
    MirrorLakeCombatProvider,
    MirrorLakeRoundCoordinator,
    MirrorLakeStormHitterCombatProvider,
)
from src.sprinty_client import SprintyClient
from src.utils import use_potion


WATERWORKS_DUO_PROFILE_NAME = "Waterworks Duo Farm"
WATERWORKS_STORM_PROFILE_NAME = "Waterworks Storm Hitter"
WATERWORKS_DEATH_PROFILE_NAME = "Waterworks Death Support"


class WaterworksRoundCoordinator(MirrorLakeRoundCoordinator):
    def __init__(self, fight_entity_name: str = ""):
        super().__init__(fight_entity_name)
        normalized = re.sub(r"[^a-z0-9]", "", fight_entity_name.casefold())
        self.is_luska_fight = "luska" in normalized or "charmbeak" in normalized
        self.is_sylster_fight = any(
            marker in normalized
            for marker in ("sylster", "glowstorm", "trigauntletangler", "final")
        )
        self.is_tse_tse_fight = False
        self.is_elephant_guardian_fight = False
        self.is_all_storm_goliath_fight = False
        self.fight_number = None
        self.cheat_policy_name = (
            "Waterworks Luska policy"
            if self.is_luska_fight
            else "Waterworks Sylster policy"
            if self.is_sylster_fight
            else "none"
        )
        self.death_support_resolves_before_storm = False
        self.death_resolution_reason = (
            "Waterworks route enters p1 Storm first and p2 Death second; current executor "
            "does not prove Death support resolves before Storm's hit, so same-turn Death "
            "support is treated as next-round support."
        )

    def sylster_phase(self, round_number: int) -> Tuple[str, str]:
        if not self.is_sylster_fight:
            return "normal", "not the Sylster encounter"
        if round_number <= 0:
            return "trap", "first cycle is treated as trap/prism-friendly"
        phase = "blade" if round_number % 2 else "trap"
        return phase, (
            "combat API does not expose Sylster's cheat-cycle flag; using a conservative "
            f"relative-round alternation approximation (round={round_number})"
        )

    def current_death_action_for_storm(self, round_number: int) -> Optional[Dict[str, Any]]:
        action = super().current_balance_action(round_number)
        if action is None:
            return None
        if not self.death_support_resolves_before_storm:
            logger.info(
                f"Storm Death Duo same-turn support not counted: round={round_number}, "
                f"death_action={action}, reason={self.death_resolution_reason}"
            )
            return None
        logger.info(
            f"Storm Death Duo same-turn support counted: round={round_number}, "
            f"death_action={action}, reason={self.death_resolution_reason}"
        )
        return action

    def current_balance_action(self, round_number: int) -> Optional[Dict[str, Any]]:
        return self.current_death_action_for_storm(round_number)


class WaterworksDeathSupportCombatProvider(MirrorLakeCombatProvider):
    def __init__(
        self,
        cast_time: float = 0.2,
        coordinator: Optional[WaterworksRoundCoordinator] = None,
    ):
        super().__init__(cast_time, coordinator or WaterworksRoundCoordinator())
        self._pass_streak = 0

    async def get_relative_round(self, round_number: int) -> Optional[PriorityLine]:
        try:
            return await self._build_priority(round_number)
        except Exception:
            logger.exception("Waterworks Death support decision failed; passing safely.")
            return self._priority(None)

    async def _build_priority(self, round_number: int) -> PriorityLine:
        allies = await self._safe_call(self.combat.get_allies, [])
        enemies = await self._enemy_state()
        living = [enemy for enemy in enemies if enemy["health"] > 0]
        bosses = [enemy for enemy in living if enemy["is_boss"]]
        castable = await self._cards(castable=True)
        hand = await self._cards(castable=False)
        phase, phase_reason = self.coordinator.sylster_phase(round_number)

        logger.info(
            f"Waterworks Death state: fight={self.coordinator.fight_entity_name!r}, "
            f"Luska_detected={self.coordinator.is_luska_fight}, "
            f"Sylster_detected={self.coordinator.is_sylster_fight}, round={round_number}, "
            f"Sylster_phase={phase}, phase_reason={phase_reason}, "
            f"hand={[card['name'] for card in hand]}, castables={[card['name'] for card in castable]}, "
            f"enemies={self._readable_enemies(enemies)}."
        )

        if len(allies) != 1:
            logger.warning(
                f"Waterworks Death expected exactly one Storm ally but found {len(allies)}; "
                "targeting is unsafe, so support spells are blocked."
            )
            return await self._reshuffle_or_pass(hand, castable, living, round_number, "ally target unresolved")

        storm = allies[0]
        storm_owner_id = await self._member_owner_id(storm, 0)
        best_boss = max(bosses, key=lambda enemy: (enemy["health"], -enemy["index"]), default=None)
        best_enemy = max(living, key=lambda enemy: (enemy["is_boss"], enemy["health"], -enemy["index"]), default=None)

        sharpen = self._first_card(castable, {"Sharpened Blade", "Sharpened"})
        potent = self._first_card(castable, {"Potent Trap", "Potent"})
        mass_feint = self._first_card(castable, {"Mass Feint"}, allow_contains=True)
        elemental = self._first_card(castable, {"Elemental Blade", "Tri Blade", "TriBlade"}, allow_contains=True)
        dark_tribute = self._first_card(castable, {"Dark Tribute"}, allow_contains=True)
        feint = self._first_card(castable, {"Feint"})
        curse = self._first_card(castable, {"Curse"})
        hex_card = self._first_card(castable, {"Hex"})

        candidates: List[Tuple[str, Dict[str, Any], Optional[Dict[str, Any]], Any, int, TargetType, Optional[int], str]] = []

        if self.coordinator.is_luska_fight:
            logger.info(
                "Waterworks Luska ink state is not exposed by the current combat API. "
                "Storm entered first and is treated as the intended inked hitter; Death is conservatively "
                "treated as non-inked. Death enemy-targeted single-target support is blocked, but "
                "ally-targeted support on Storm is allowed because it does not target Luska."
            )
            if elemental and sharpen:
                candidates.append((
                    "Sharpened Elemental Blade",
                    elemental,
                    sharpen,
                    storm,
                    storm_owner_id,
                    TargetType.type_ally,
                    0,
                    "safe ally-targeted Luska support",
                ))
            if elemental:
                candidates.append((
                    "Elemental Blade",
                    elemental,
                    None,
                    storm,
                    storm_owner_id,
                    TargetType.type_ally,
                    0,
                    "safe ally-targeted Luska support",
                ))
            if dark_tribute:
                candidates.append((
                    "Dark Tribute",
                    dark_tribute,
                    None,
                    storm,
                    storm_owner_id,
                    TargetType.type_ally,
                    0,
                    "safe ally-targeted Luska support",
                ))
            if mass_feint and living:
                candidates.append((
                    "Mass Feint",
                    mass_feint,
                    None,
                    living[0]["member"],
                    living[0]["owner_id"],
                    TargetType.type_enemies,
                    None,
                    "all-enemy support is the only enemy-targeted Luska support allowed",
                ))
        else:
            allow_traps = not self.coordinator.is_sylster_fight or phase == "trap"
            allow_blades = not self.coordinator.is_sylster_fight or phase == "blade"
            logger.info(
                f"Waterworks Death phase permissions: blades_allowed={allow_blades}, "
                f"traps_allowed={allow_traps}, phase_uncertain={self.coordinator.is_sylster_fight}."
            )

            if allow_traps and best_boss and feint and potent:
                candidates.append((
                    "Potent Feint",
                    feint,
                    potent,
                    best_boss["member"],
                    best_boss["owner_id"],
                    TargetType.type_enemy,
                    best_boss["index"],
                    "boss fight support priority",
                ))
            if allow_traps and best_boss and feint:
                candidates.append((
                    "Feint",
                    feint,
                    None,
                    best_boss["member"],
                    best_boss["owner_id"],
                    TargetType.type_enemy,
                    best_boss["index"],
                    "boss fight support priority",
                ))
            elif feint and not best_boss:
                logger.info("Waterworks Death skipped Feint because no living boss exists; Feint is boss-only.")

            if allow_blades:
                if elemental and sharpen:
                    candidates.append((
                        "Sharpened Elemental Blade",
                        elemental,
                        sharpen,
                        storm,
                        storm_owner_id,
                        TargetType.type_ally,
                        0,
                        "Storm support blade priority",
                    ))
                if elemental:
                    candidates.append((
                        "Elemental Blade",
                        elemental,
                        None,
                        storm,
                        storm_owner_id,
                        TargetType.type_ally,
                        0,
                        "Storm support blade priority",
                    ))
                if dark_tribute:
                    candidates.append((
                        "Dark Tribute",
                        dark_tribute,
                        None,
                        storm,
                        storm_owner_id,
                        TargetType.type_ally,
                        0,
                        "safe Storm support utility",
                    ))

            if allow_traps and best_enemy:
                if curse:
                    candidates.append((
                        "Curse",
                        curse,
                        None,
                        best_enemy["member"],
                        best_enemy["owner_id"],
                        TargetType.type_enemy,
                        best_enemy["index"],
                        "fallback enemy support",
                    ))
                if hex_card:
                    candidates.append((
                        "Hex",
                        hex_card,
                        None,
                        best_enemy["member"],
                        best_enemy["owner_id"],
                        TargetType.type_enemy,
                        best_enemy["index"],
                        "fallback enemy support",
                    ))

        logger.debug(
            f"Waterworks Death support candidates={[(candidate[0], candidate[7]) for candidate in candidates]}; "
            f"boss_target={best_boss['name'] if best_boss else None!r}, "
            f"general_target={best_enemy['name'] if best_enemy else None!r}."
        )
        blocked_cards = []
        if self.coordinator.is_luska_fight:
            for blocked in (feint, curse, hex_card):
                if blocked:
                    blocked_cards.append((blocked["name"], "blocked by Luska non-inked single-target policy"))
        if self.coordinator.is_sylster_fight:
            if phase != "trap":
                for blocked in (feint, curse, hex_card):
                    if blocked:
                        blocked_cards.append((blocked["name"], "blocked during Sylster blade/positive-charm phase"))
            if phase != "blade":
                for blocked in (elemental, dark_tribute):
                    if blocked:
                        blocked_cards.append((blocked["name"], "blocked during Sylster trap/prism phase"))
        if blocked_cards:
            logger.info(f"Waterworks Death cheat-policy blocked cards={blocked_cards}.")

        for label, card, enchant, target, owner_id, target_type, target_index, reason_detail in candidates:
            duplicate, duplicate_reason = await self._duplicate_effect(
                label,
                target,
                owner_id,
                card,
                enchant,
                round_number,
            )
            if duplicate:
                logger.info(f"Waterworks Death skipped {label}: duplicate={duplicate_reason}.")
                continue
            self._remember_action(label, owner_id, card, enchant, round_number)
            if target_type != TargetType.type_enemies:
                support_plan = await self._support_action_effects(label, card, enchant, owner_id)
                self.coordinator.publish_balance_action(round_number, support_plan)
                logger.info(
                    f"Storm Death Duo published Death planned action for coordination: round={round_number}, "
                    f"action={support_plan}, counted_by_storm_this_round="
                    f"{self.coordinator.death_support_resolves_before_storm}, "
                    f"resolution_reason={self.coordinator.death_resolution_reason}"
                )
            logger.info(
                f"Waterworks Death selected {label}; target={target_type.name}({target_index}), "
                f"duplicate_check={duplicate_reason}, "
                f"Luska_safe={not self.coordinator.is_luska_fight or target_type in {TargetType.type_ally, TargetType.type_enemies}}, "
                f"Sylster_phase={phase}, reason={reason_detail}."
            )
            self._pass_streak = 0
            return self._priority(self._named_action(card, target_type, target_index, enchant_card=enchant))

        return await self._reshuffle_or_pass(hand, castable, living, round_number, "no useful non-duplicate support action")

    async def _reshuffle_or_pass(
        self,
        hand: List[Dict[str, Any]],
        castable: List[Dict[str, Any]],
        living: List[Dict[str, Any]],
        round_number: int,
        reason: str,
    ) -> PriorityLine:
        reshuffle_in_hand = self._first_card(hand, {"Reshuffle"}, allow_contains=True)
        reshuffle = self._first_card(castable, {"Reshuffle"}, allow_contains=True)
        storm_needs_setup = self.coordinator.storm_still_needs_setup(round_number)
        useful = bool(living and storm_needs_setup)
        logger.info(
            f"Waterworks Death Reshuffle state: in_hand={reshuffle_in_hand is not None}, "
            f"castable={reshuffle is not None}, fight_continuing={bool(living)}, "
            f"Storm_still_needs_setup={storm_needs_setup}, useful={useful}, prior_reason={reason}."
        )
        if reshuffle and useful:
            logger.info("Waterworks Death selected Reshuffle on self because safe support is exhausted.")
            return self._priority(self._named_action(reshuffle, TargetType.type_self))
        logger.info(
            "Waterworks Death passing safely: no legal useful support remains and Reshuffle is unavailable or unnecessary."
        )
        self._pass_streak += 1
        if self._pass_streak >= 2:
            logger.warning(
                f"Storm Death Duo anti-pass-loop: Death has passed {self._pass_streak} consecutive turns; "
                f"reason={reason}, hand={[card['name'] for card in hand]}, castables={[card['name'] for card in castable]}."
            )
        return self._priority(None)


class WaterworksStormHitterCombatProvider(MirrorLakeStormHitterCombatProvider):
    def __init__(
        self,
        cast_time: float = 0.2,
        coordinator: Optional[WaterworksRoundCoordinator] = None,
    ):
        super().__init__(cast_time, coordinator or WaterworksRoundCoordinator())
        self._waterworks_phase = "normal"
        self._pass_streak = 0

    async def _cards(self, castable: bool) -> List[Dict[str, Any]]:
        cards = await super()._cards(castable)
        if not castable or not self.coordinator.is_sylster_fight:
            return cards
        if self._waterworks_phase == "trap":
            blocked = {"stormblade", "galvanicfield"}
            filtered = [card for card in cards if card["normalized"] not in blocked]
            logger.info(
                f"Waterworks Sylster trap phase blocked positive charm/aura setup cards="
                f"{[card['name'] for card in cards if card not in filtered]}."
            )
            return filtered
        if self._waterworks_phase == "blade":
            blocked = {"stormprism", "massstormprism"}
            filtered = [card for card in cards if card["normalized"] not in blocked]
            logger.info(
                f"Waterworks Sylster blade phase blocked prism setup cards="
                f"{[card['name'] for card in cards if card not in filtered]}."
            )
            return filtered
        return cards

    async def get_relative_round(self, round_number: int) -> Optional[PriorityLine]:
        phase, phase_reason = self.coordinator.sylster_phase(round_number)
        self._waterworks_phase = phase
        logger.info(
            f"Waterworks Storm decision: fight={self.coordinator.fight_entity_name!r}, "
            f"Luska_detected={self.coordinator.is_luska_fight}, "
            f"Sylster_detected={self.coordinator.is_sylster_fight}, round={round_number}, "
            f"Sylster_phase={phase}, phase_reason={phase_reason}. "
            "AoE-only lethal logic is active; current health/school/wards override route assumptions."
        )
        logger.info(
            f"Storm Death Duo turn-order policy: Death_support_resolves_before_Storm="
            f"{self.coordinator.death_support_resolves_before_storm}; "
            f"reason={self.coordinator.death_resolution_reason}"
        )
        try:
            priority = await self._build_priority(round_number)
            if await self._is_pass_only_priority(priority):
                progress = await self._progress_aoe_if_needed(round_number)
                if progress is not None:
                    self._pass_streak = 0
                    return progress
                self._pass_streak += 1
                if self._pass_streak >= 2:
                    logger.warning(
                        f"Storm Death Duo anti-pass-loop: Storm has passed {self._pass_streak} consecutive turns; "
                        "no lethal hit, no useful setup, and no safe progress AoE was available."
                    )
            else:
                self._pass_streak = 0
            return priority
        except Exception:
            logger.exception("Waterworks Storm hitter decision failed; passing safely.")
            return self._priority(None)

    def _max_setup_rounds(self) -> int:
        client = getattr(self.combat, "client", None)
        value = getattr(client, "storm_death_max_setup_rounds", 3)
        try:
            return max(0, int(value))
        except (TypeError, ValueError):
            return 3

    def _allow_progress_aoe(self) -> bool:
        client = getattr(self.combat, "client", None)
        return bool(getattr(client, "storm_death_allow_nonlethal_progress_aoe", True))

    async def _is_pass_only_priority(self, priority: Optional[PriorityLine]) -> bool:
        if priority is None or not priority.priorities:
            return True
        for action in priority.priorities:
            try:
                card = action.move.card
                name = getattr(card, "name", "")
                if self._normalize_name(name) != "pass":
                    return False
            except Exception:
                return False
        return True

    async def _progress_aoe_if_needed(self, round_number: int) -> Optional[PriorityLine]:
        if not self._allow_progress_aoe():
            logger.info("Storm Death Duo progress AoE disabled by profile setting.")
            return None
        if round_number < self._max_setup_rounds():
            logger.info(
                f"Storm Death Duo progress AoE held: round={round_number}, "
                f"max_setup_rounds={self._max_setup_rounds()}."
            )
            return None

        enemies = await self._enemy_state()
        living = [enemy for enemy in enemies if enemy["health"] > 0]
        castable = await self._cards(castable=True)
        hand = await self._cards(castable=False)
        tempest = self._first_card(castable, {"Tempest"}, allow_contains=True, side_board=False)
        storm_lord = self._first_card(castable, {"Storm Lord"}, allow_contains=True, side_board=False)
        storm_lord_tc = self._first_card(castable, {"Storm Lord"}, allow_contains=True, side_board=True)
        mass_storm_prism = self._first_card(castable, {"Mass Storm Prism"})
        storm_prism = self._first_card(castable, {"Storm Prism"})
        unprismed_storm_enemies = []
        for enemy in living:
            prism_present = await self._enemy_has_storm_prism(enemy["member"])
            if enemy["school_id"] == 83375795 and not prism_present:
                unprismed_storm_enemies.append(enemy)

        if unprismed_storm_enemies and (mass_storm_prism or storm_prism):
            logger.info(
                f"Storm Death Duo progress AoE blocked by unprismed Storm enemies="
                f"{[enemy['name'] for enemy in unprismed_storm_enemies]}; Prism setup remains available."
            )
            return None

        selected = tempest or storm_lord or storm_lord_tc
        if selected is None:
            logger.warning(
                f"Storm Death Duo progress AoE unavailable: round={round_number}, "
                f"hand={[card['name'] for card in hand]}, castables={[card['name'] for card in castable]}."
            )
            return None

        logger.warning(
            f"Storm Death Duo anti-stall progress hit selected: spell={selected['name']!r}, "
            f"round={round_number}, max_setup_rounds={self._max_setup_rounds()}, "
            f"living_enemies={self._readable_enemies(living)}, "
            f"hand={[card['name'] for card in hand]}, castables={[card['name'] for card in castable]}. "
            "This is intentionally non-lethal progress because setup appears exhausted."
        )
        return self._priority(self._named_action(selected, TargetType.type_enemies))

    def _active_support_action_for_kill_check(self, round_number: int) -> Optional[Dict[str, Any]]:
        if hasattr(self.coordinator, "current_death_action_for_storm"):
            return self.coordinator.current_death_action_for_storm(round_number)
        return self.coordinator.current_balance_action(round_number)


async def recover_waterworks_health_and_mana(
    clients: List[Client],
    context: str,
) -> bool:
    if not clients:
        return True
    leader = clients[0]
    enabled = bool(getattr(leader, "waterworks_heal_between_major_fights", True))
    threshold = float(getattr(leader, "waterworks_health_threshold", 0.80) or 0.80)
    mana_enabled = bool(getattr(leader, "waterworks_mana_recovery_enabled", True))
    mana_threshold = float(getattr(leader, "waterworks_mana_threshold", 0.20) or 0.20)
    timeout = float(getattr(leader, "waterworks_recovery_timeout_seconds", 5.0) or 5.0)
    radius = float(getattr(leader, "waterworks_wisp_scan_radius", 1800.0) or 1800.0)
    potion_enabled = bool(getattr(leader, "waterworks_use_potion_fallback", True))
    stop_if_unhealed = bool(getattr(leader, "waterworks_stop_if_low_health_no_heal", False))
    if not enabled and not mana_enabled:
        logger.debug(f"Waterworks recovery disabled for context={context!r}.")
        return True

    async def state(client: Client) -> Dict[str, Any]:
        health = int(await client.stats.current_hitpoints())
        max_health = max(1, int(await client.stats.max_hitpoints()))
        mana = int(await client.stats.current_mana())
        max_mana = max(1, int(await client.stats.max_mana()))
        return {
            "health": health,
            "max_health": max_health,
            "health_ratio": health / max_health,
            "mana": mana,
            "max_mana": max_mana,
            "mana_ratio": mana / max_mana,
        }

    logger.info(
        f"Waterworks health/mana recovery started: context={context!r}, health_threshold={threshold:.0%}, "
        f"mana_enabled={mana_enabled}, mana_threshold={mana_threshold:.0%}, radius={radius}, timeout={timeout}s, "
        f"potion_fallback={potion_enabled}."
    )
    unresolved_health = []
    for client in clients:
        before = await state(client)
        logger.info(f"Waterworks recovery before: client={client.title}, state={before}.")
        deadline = asyncio.get_running_loop().time() + timeout
        visited_ids = set()
        while asyncio.get_running_loop().time() < deadline:
            current = await state(client)
            needs_health = enabled and current["health_ratio"] < threshold
            needs_mana = mana_enabled and current["mana_ratio"] < mana_threshold
            if not needs_health and not needs_mana:
                break
            sprinter = SprintyClient(client)
            entities = await (sprinter.get_health_wisps(visited_ids) if needs_health else sprinter.get_mana_wisps(visited_ids))
            position = await client.body.position()
            candidates = []
            for entity in entities:
                try:
                    entity_position = await entity.location()
                    distance = position.distance(entity_position)
                    if distance <= radius:
                        candidates.append((distance, entity, entity_position))
                except Exception:
                    continue
            if not candidates:
                logger.debug(
                    f"Waterworks recovery found no nearby {'health' if needs_health else 'mana'} wisp "
                    f"for {client.title}; context={context!r}."
                )
                break
            _, entity, entity_position = min(candidates, key=lambda item: item[0])
            try:
                visited_ids.add(await entity.global_id_full())
            except Exception:
                pass
            await client.teleport(entity_position)
            await asyncio.sleep(0.6)

        after_wisps = await state(client)
        needs_potion = (
            (enabled and after_wisps["health_ratio"] < threshold)
            or (mana_enabled and after_wisps["mana_ratio"] < mana_threshold)
        )
        if needs_potion and potion_enabled:
            potion_charge = float(await client.stats.potion_charge())
            logger.info(
                f"Waterworks potion fallback: client={client.title}, charge={potion_charge}, "
                f"state={after_wisps}."
            )
            if potion_charge >= 1.0:
                await use_potion(client)
                await asyncio.sleep(1.0)
        final = await state(client)
        logger.info(f"Waterworks recovery complete: client={client.title}, state={final}.")
        if enabled and final["health_ratio"] < threshold:
            unresolved_health.append(client.title)

    if unresolved_health and stop_if_unhealed:
        logger.error(
            f"Waterworks recovery failed for clients={unresolved_health}; configured to stop rather than continue."
        )
        return False
    if unresolved_health:
        logger.warning(
            f"Waterworks recovery left clients below threshold={unresolved_health}; continuing because "
            "waterworks_stop_if_low_health_no_heal is false."
        )
    return True
