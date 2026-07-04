from typing import Any, Dict, List, Optional, Tuple

from loguru import logger
from wizwalker.extensions.wizsprinter.combat_backends.combat_api import MoveConfig, PriorityLine, TargetType

from src.mirror_lake_combat import (
    MirrorLakeCombatProvider,
    MirrorLakeRoundCoordinator,
    MirrorLakeStormHitterCombatProvider,
)


STORM_DEATH_DUO_PROFILE_NAME = "Storm Death Duo Combat"
STORM_DEATH_STORM_PROFILE_NAME = "Storm Death Duo Storm Hitter"
STORM_DEATH_DEATH_PROFILE_NAME = "Storm Death Duo Death Support"
DEATH_QUESTING_STORM_CARRY_PROFILE_NAME = "Death Questing Storm Carry Combat"
DEATH_QUESTING_DEATH_PROFILE_NAME = "Death Questing Storm Carry Death Support"
DEATH_QUESTING_STORM_PROFILE_NAME = "Death Questing Storm Carry Storm Hitter"
DEATH_LIFE_QUESTING_STORM_CARRY_PROFILE_NAME = "Death Life Questing Storm Carry Combat"
DEATH_LIFE_QUESTING_DEATH_PROFILE_NAME = "Death Life Questing Storm Carry Death Support"
DEATH_LIFE_QUESTING_STORM_PROFILE_NAME = "Death Life Questing Storm Carry Storm Hitter"
DEATH_LIFE_QUESTING_LIFE_PROFILE_NAME = "Death Life Questing Storm Carry Life Support"
STORM_SCHOOL_ID = 83375795


class StormDeathDuoRoundCoordinator(MirrorLakeRoundCoordinator):
    def __init__(self, fight_entity_name: str = ""):
        super().__init__(fight_entity_name)
        self.cheat_policy_name = "none"
        self.death_support_resolves_before_storm = False
        self.death_resolution_reason = (
            "No route-provided turn-order proof is available; same-turn Death support is treated as "
            "next-round support until a route coordinator proves Death resolves before Storm."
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

    def support_phase_permissions(self, round_number: int) -> Tuple[bool, bool, str]:
        return True, True, "no route cheat policy"

    def support_action_allowed(
        self,
        label: str,
        target_type: TargetType,
        target_role: str,
        round_number: int,
    ) -> Tuple[bool, str]:
        return True, "no route cheat policy"


class StormDeathDuoDeathSupportCombatProvider(MirrorLakeCombatProvider):
    def __init__(
        self,
        cast_time: float = 0.2,
        coordinator: Optional[StormDeathDuoRoundCoordinator] = None,
    ):
        super().__init__(cast_time, coordinator or StormDeathDuoRoundCoordinator())
        self._pass_streak = 0

    async def get_relative_round(self, round_number: int) -> Optional[PriorityLine]:
        try:
            return await self._build_priority(round_number)
        except Exception:
            logger.exception("Storm Death Duo Death support decision failed; passing safely.")
            return self._priority(None)

    async def _build_priority(self, round_number: int) -> PriorityLine:
        allies = await self._safe_call(self.combat.get_allies, [])
        enemies = await self._enemy_state()
        living = [enemy for enemy in enemies if enemy["health"] > 0]
        bosses = [enemy for enemy in living if enemy["is_boss"]]
        castable = await self._cards(castable=True)
        hand = await self._cards(castable=False)
        allow_blades, allow_traps, phase_reason = self.coordinator.support_phase_permissions(round_number)

        logger.info(
            f"Storm Death Duo Death state: cheat_policy={self.coordinator.cheat_policy_name!r}, "
            f"round={round_number}, phase_permissions={{'blades': {allow_blades}, 'traps': {allow_traps}}}, "
            f"phase_reason={phase_reason}, hand={[card['name'] for card in hand]}, "
            f"castables={[card['name'] for card in castable]}, enemies={self._readable_enemies(enemies)}."
        )

        storm_selection = await self._select_storm_ally(allies)
        if storm_selection is None:
            logger.warning(
                f"Storm Death Duo support could not find a Storm ally; allies="
                f"{await self._readable_allies(allies)}. Targeting is unsafe, so support spells are blocked."
            )
            return await self._reshuffle_or_pass(hand, castable, living, round_number, "ally target unresolved")

        storm, storm_ally_index, storm_owner_id, storm_reason = storm_selection
        logger.info(
            f"Storm Death Duo support target selected: ally_index={storm_ally_index}, "
            f"owner_id={storm_owner_id}, reason={storm_reason}, allies={await self._readable_allies(allies)}."
        )
        best_boss = max(bosses, key=lambda enemy: (enemy["health"], -enemy["index"]), default=None)
        best_enemy = max(living, key=lambda enemy: (enemy["is_boss"], enemy["health"], -enemy["index"]), default=None)
        storm_can_kill = (
            self.coordinator.storm_round in {round_number, round_number - 1}
            and self.coordinator.storm_can_kill
        )

        sharpen = self._first_card(castable, {"Sharpened Blade", "Sharpened"})
        potent = self._first_card(castable, {"Potent Trap", "Potent"})
        elemental = self._first_card(castable, {"Elemental Blade", "Tri Blade", "TriBlade"}, allow_contains=True)
        dark_tribute = self._first_card(castable, {"Dark Tribute", "Dark Pact"}, allow_contains=True)
        feint = self._first_card(castable, {"Feint"})
        curse = self._first_card(castable, {"Curse"})
        hex_card = self._first_card(castable, {"Hex"}, allow_contains=True)
        plague = self._first_card(castable, {"Virulent Plague", "Plague"}, allow_contains=True)

        candidates: List[Tuple[str, Dict[str, Any], Optional[Dict[str, Any]], Any, int, TargetType, Optional[int], str, str]] = []

        if best_boss and allow_traps:
            if feint and potent:
                candidates.append((
                    "Potent Feint",
                    feint,
                    potent,
                    best_boss["member"],
                    best_boss["owner_id"],
                    TargetType.type_enemy,
                    best_boss["index"],
                    "boss",
                    "boss fight support priority",
                ))
            if feint:
                candidates.append((
                    "Feint",
                    feint,
                    None,
                    best_boss["member"],
                    best_boss["owner_id"],
                    TargetType.type_enemy,
                    best_boss["index"],
                    "boss",
                    "boss fight support priority",
                ))
        elif feint and not best_boss:
            logger.info("Storm Death Duo Death skipped Feint because no living boss exists; Feint is boss-only.")

        if allow_blades and not storm_can_kill:
            if elemental and sharpen:
                candidates.append((
                    "Sharpened Elemental Blade",
                    elemental,
                    sharpen,
                    storm,
                    storm_owner_id,
                    TargetType.type_ally,
                    storm_ally_index,
                    "storm",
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
                    storm_ally_index,
                    "storm",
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
                    storm_ally_index,
                    "storm",
                    "safe Storm support utility",
                ))
        elif storm_can_kill:
            logger.info("Storm Death Duo Death may pass/use utility: Storm has already published a lethal plan.")

        if allow_traps and best_enemy and not storm_can_kill:
            if curse:
                candidates.append((
                    "Curse",
                    curse,
                    None,
                    best_enemy["member"],
                    best_enemy["owner_id"],
                    TargetType.type_enemy,
                    best_enemy["index"],
                    "boss" if best_enemy["is_boss"] else "enemy",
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
                    "boss" if best_enemy["is_boss"] else "enemy",
                    "fallback enemy support",
                ))
            if plague:
                candidates.append((
                    "Virulent Plague",
                    plague,
                    None,
                    best_enemy["member"],
                    best_enemy["owner_id"],
                    TargetType.type_enemies,
                    None,
                    "enemies",
                    "defensive utility fallback",
                ))

        logger.info(
            f"Storm Death Duo Death candidates={[(candidate[0], candidate[8]) for candidate in candidates]}, "
            f"boss_target={best_boss['name'] if best_boss else None!r}, "
            f"general_target={best_enemy['name'] if best_enemy else None!r}, storm_can_kill={storm_can_kill}."
        )

        blocked_cards = []
        for label, card, enchant, target, owner_id, target_type, target_index, target_role, reason_detail in candidates:
            allowed, policy_reason = self.coordinator.support_action_allowed(
                label,
                target_type,
                target_role,
                round_number,
            )
            if not allowed:
                blocked_cards.append((label, policy_reason))
                continue

            duplicate, duplicate_reason = await self._duplicate_effect(
                label,
                target,
                owner_id,
                card,
                enchant,
                round_number,
            )
            if duplicate:
                logger.info(f"Storm Death Duo Death skipped {label}: duplicate={duplicate_reason}.")
                continue
            self._remember_action(label, owner_id, card, enchant, round_number)
            if target_type != TargetType.type_enemies:
                support_plan = await self._support_action_effects(label, card, enchant, owner_id)
                self.coordinator.publish_balance_action(round_number, support_plan)
                logger.info(
                    f"Storm Death Duo published Death planned action: round={round_number}, "
                    f"action={support_plan}, counted_by_storm_this_round="
                    f"{self.coordinator.death_support_resolves_before_storm}, "
                    f"resolution_reason={self.coordinator.death_resolution_reason}"
                )
            logger.info(
                f"Storm Death Duo Death selected {label}; target={target_type.name}({target_index}), "
                f"duplicate_check={duplicate_reason}, cheat_policy={self.coordinator.cheat_policy_name!r}, "
                f"policy_reason={policy_reason}, reason={reason_detail}."
            )
            self._pass_streak = 0
            return self._priority(self._named_action(card, target_type, target_index, enchant_card=enchant))

        if blocked_cards:
            logger.info(
                f"Storm Death Duo Death cheat-policy blocked cards={blocked_cards}; "
                f"policy={self.coordinator.cheat_policy_name!r}."
            )

        return await self._reshuffle_or_pass(hand, castable, living, round_number, "no useful non-duplicate support action")

    async def _ally_school_id(self, ally) -> Optional[int]:
        try:
            participant = await ally.get_participant()
            return await participant.primary_magic_school_id()
        except Exception:
            return None

    async def _readable_allies(self, allies) -> List[Dict[str, Any]]:
        result = []
        for index, ally in enumerate(allies):
            result.append({
                "index": index,
                "owner_id": await self._member_owner_id(ally, index),
                "name": await self._safe_call(ally.name, "<unreadable>"),
                "school_id": await self._ally_school_id(ally),
            })
        return result

    async def _select_storm_ally(self, allies) -> Optional[Tuple[Any, int, int, str]]:
        if not allies:
            return None
        readable = []
        for index, ally in enumerate(allies):
            owner_id = await self._member_owner_id(ally, index)
            school_id = await self._ally_school_id(ally)
            readable.append((ally, index, owner_id, school_id))

        storm_allies = [
            (ally, index, owner_id, school_id)
            for ally, index, owner_id, school_id in readable
            if school_id == STORM_SCHOOL_ID
        ]
        if storm_allies:
            ally, index, owner_id, _ = storm_allies[0]
            return ally, index, owner_id, "primary magic school is Storm"
        if len(readable) == 1:
            ally, index, owner_id, school_id = readable[0]
            return ally, index, owner_id, f"single ally fallback; school_id={school_id}"
        return None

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
            f"Storm Death Duo Death Reshuffle/pass state: in_hand={reshuffle_in_hand is not None}, "
            f"castable={reshuffle is not None}, fight_continuing={bool(living)}, "
            f"Storm_still_needs_setup={storm_needs_setup}, useful={useful}, prior_reason={reason}."
        )
        if reshuffle and useful:
            logger.info("Storm Death Duo Death selected Reshuffle on self because support is exhausted.")
            self._pass_streak = 0
            return self._priority(self._named_action(reshuffle, TargetType.type_self))
        self._pass_streak += 1
        logger.info(
            "Storm Death Duo Death passing safely: no legal useful support remains and Reshuffle is "
            "unavailable or unnecessary."
        )
        if self._pass_streak >= 2:
            logger.warning(
                f"Storm Death Duo anti-pass-loop: Death has passed {self._pass_streak} consecutive turns; "
                f"reason={reason}, hand={[card['name'] for card in hand]}, castables={[card['name'] for card in castable]}."
            )
        return self._priority(None)


class StormDeathDuoStormHitterCombatProvider(MirrorLakeStormHitterCombatProvider):
    def __init__(
        self,
        cast_time: float = 0.2,
        coordinator: Optional[StormDeathDuoRoundCoordinator] = None,
    ):
        super().__init__(cast_time, coordinator or StormDeathDuoRoundCoordinator())
        self._pass_streak = 0
        self._current_round = 0
        self._last_enemy_roster: Optional[Tuple[int, ...]] = None
        self._last_enemy_roster_change_round = -999
        self._aoe_hold_reason: Optional[str] = None

    def _elephant_cheat_state(self, enemies: List[Dict[str, Any]]) -> Dict[str, Any]:
        return {
            "detected": False,
            "detection_reason": (
                "generic Storm Death Duo Combat has no route-provided Elephant cheat policy"
            ),
            "elephant": None,
            "guardians": [],
            "guardians_alive": False,
        }

    async def get_relative_round(self, round_number: int) -> Optional[PriorityLine]:
        self._current_round = round_number
        self._aoe_hold_reason = await self._early_aoe_hold_reason(round_number)
        logger.info(
            f"Storm Death Duo Storm decision: fight={self.coordinator.fight_entity_name!r}, "
            f"cheat_policy={self.coordinator.cheat_policy_name!r}, round={round_number}. "
            "Storm critical is forced/assumed by the inherited detailed damage calculator."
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
                priority = await self._priority_with_failure_fallback(priority, round_number)
            return priority
        except Exception:
            logger.exception("Storm Death Duo Storm hitter decision failed; passing safely.")
            return self._priority(None)

    async def _cards(self, castable: bool) -> List[Dict[str, Any]]:
        cards = await super()._cards(castable)
        if not castable or not self._aoe_hold_reason:
            return cards

        held_damage_names = {"tempest", "stormlord", "glowbugsquall", "sirens"}
        filtered = [
            card for card in cards
            if card["normalized"] not in held_damage_names
        ]
        held = [card["name"] for card in cards if card not in filtered]
        if held:
            logger.info(
                f"Storm Death Duo Storm holding AoE/damage cards this round: held={held}, "
                f"reason={self._aoe_hold_reason}. Setup/support cards may still be selected."
            )
        return filtered

    async def _early_aoe_hold_reason(self, round_number: int) -> Optional[str]:
        min_aoe_round = self._min_aoe_round()
        enemies = await self._enemy_state()
        living_roster = tuple(sorted(enemy["owner_id"] for enemy in enemies if enemy["health"] > 0))
        if self._last_enemy_roster != living_roster:
            logger.info(
                f"Storm Death Duo enemy roster changed: previous={self._last_enemy_roster}, "
                f"current={living_roster}, round={round_number}, enemies={self._readable_enemies(enemies)}."
            )
            self._last_enemy_roster = living_roster
            self._last_enemy_roster_change_round = round_number

        if round_number < min_aoe_round:
            return (
                f"configured early-fight join buffer active: round={round_number}, "
                f"minimum_aoe_round={min_aoe_round}"
            )
        if round_number - self._last_enemy_roster_change_round < 1:
            return (
                f"enemy roster changed this round; waiting one round so late-joining enemies become "
                f"valid AoE targets"
            )
        return None

    def _min_aoe_round(self) -> int:
        client = getattr(self.combat, "client", None)
        value = getattr(client, "storm_death_min_aoe_round", 1)
        try:
            return max(0, int(value))
        except (TypeError, ValueError):
            return 1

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
            if enemy["school_id"] == STORM_SCHOOL_ID and not prism_present:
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

    async def _priority_with_failure_fallback(
        self,
        priority: Optional[PriorityLine],
        round_number: int,
    ) -> Optional[PriorityLine]:
        if priority is None or not priority.priorities:
            return priority
        fallback_action = await self._safe_aoe_failure_fallback(round_number)
        if fallback_action is None:
            return priority

        new_actions = []
        inserted = False
        for action in priority.priorities:
            if await self._action_is_pass(action) and not inserted:
                new_actions.append(fallback_action)
                inserted = True
            new_actions.append(action)
        if not inserted:
            new_actions.append(fallback_action)
            new_actions.append(self._pass())
        logger.info(
            f"Storm Death Duo Storm failure fallback appended before pass: "
            f"fallback={fallback_action}, original_priority={priority.priorities}, round={round_number}. "
            "If the chosen setup/enchant action cannot execute, Storm will try a safe AoE instead of standing idle."
        )
        return PriorityLine(new_actions, priority.round)

    async def _action_is_pass(self, action: MoveConfig) -> bool:
        try:
            return self._normalize_name(getattr(action.move.card, "name", "")) == "pass"
        except Exception:
            return False

    async def _safe_aoe_failure_fallback(self, round_number: int) -> Optional[MoveConfig]:
        enemies = await self._enemy_state()
        living = [enemy for enemy in enemies if enemy["health"] > 0]
        if not living:
            return None
        castable = await self._cards(castable=True)
        mass_storm_prism = self._first_card(castable, {"Mass Storm Prism"})
        storm_prism = self._first_card(castable, {"Storm Prism"})
        unprismed_storm_enemies = []
        for enemy in living:
            prism_present = await self._enemy_has_storm_prism(enemy["member"])
            if enemy["school_id"] == STORM_SCHOOL_ID and not prism_present:
                unprismed_storm_enemies.append(enemy)
        if unprismed_storm_enemies and (mass_storm_prism or storm_prism):
            logger.info(
                f"Storm Death Duo Storm failure fallback withheld: unprismed Storm enemies="
                f"{[enemy['name'] for enemy in unprismed_storm_enemies]} and Prism setup is available."
            )
            return None

        tempest = self._first_card(castable, {"Tempest"}, allow_contains=True, side_board=False)
        storm_lord = self._first_card(castable, {"Storm Lord"}, allow_contains=True, side_board=False)
        storm_lord_tc = self._first_card(castable, {"Storm Lord"}, allow_contains=True, side_board=True)
        selected = tempest or storm_lord or storm_lord_tc
        if selected is None:
            logger.info(
                f"Storm Death Duo Storm failure fallback unavailable: no castable Tempest/Storm Lord, "
                f"round={round_number}, castables={[card['name'] for card in castable]}."
            )
            return None
        return self._named_action(selected, TargetType.type_enemies)
