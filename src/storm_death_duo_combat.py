import asyncio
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
SIMPLE_DEATH_LIFE_STORM_CARRY_PROFILE_NAME = "Death Life Storm Simple Carry Combat"
SIMPLE_DLS_DEATH_PROFILE_NAME = "Death Life Storm Simple Carry Death Support"
SIMPLE_DLS_STORM_PROFILE_NAME = "Death Life Storm Simple Carry Storm Hitter"
SIMPLE_DLS_LIFE_PROFILE_NAME = "Death Life Storm Simple Carry Life Support"
STORM_SCHOOL_ID = 83375795


class StormDeathDuoRoundCoordinator(MirrorLakeRoundCoordinator):
    def __init__(self, fight_entity_name: str = ""):
        super().__init__(fight_entity_name)
        self.cheat_policy_name = "none"
        self.death_support_resolves_before_storm = False
        self.support_action_claims: Dict[Tuple[int, int, Optional[int], Optional[int]], str] = {}
        self.death_resolution_reason = (
            "No route-provided turn-order proof is available; same-turn Death support is treated as "
            "next-round support until a route coordinator proves Death resolves before Storm."
        )

    def claim_support_action(
        self,
        round_number: int,
        label: str,
        target_owner_id: int,
        base_template_id: Optional[int],
        enchant_template_id: Optional[int],
    ) -> Tuple[bool, str]:
        claim_key = (
            round_number,
            target_owner_id,
            base_template_id,
            enchant_template_id or 0,
        )
        existing = self.support_action_claims.get(claim_key)
        if existing is not None:
            return False, (
                f"same-round support action already claimed by {existing}; "
                f"target_owner_id={target_owner_id}, base={base_template_id}, enchant={enchant_template_id or 0}"
            )
        self.support_action_claims[claim_key] = label
        return True, "same-round support action claim reserved"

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

        if allow_blades:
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

        if storm_can_kill:
            logger.info(
                "Storm Death Duo support still considered blade utility even though Storm published a lethal plan; "
                "duplicate detection prevents wasting exact duplicate blades."
            )

        if best_boss and allow_traps and not storm_can_kill:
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
                    "boss support fallback after blade priority",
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
                    "boss support fallback after blade priority",
                ))
        elif feint and not best_boss:
            logger.info("Storm Death Duo support skipped Feint because no living boss exists; Feint is boss-only.")
        elif feint and storm_can_kill:
            logger.info("Storm Death Duo support saved Feint because Storm has already published a lethal plan.")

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
            claimed, claim_reason = self.coordinator.claim_support_action(
                round_number,
                label,
                owner_id,
                card.get("template_id"),
                enchant.get("template_id") if enchant else 0,
            )
            if not claimed:
                logger.info(
                    f"Storm Death Duo Death skipped {label}: {claim_reason}. "
                    "Trying the next useful support card so multiple support wizards do not waste the same blade."
                )
                continue
            self._remember_action(label, owner_id, card, enchant, round_number)
            if target_type != TargetType.type_enemies:
                support_plan = await self._support_action_effects(label, card, enchant, owner_id)
                self.coordinator.publish_balance_action(round_number, support_plan)
                logger.info(
                    f"Storm Death Duo published Death planned action: round={round_number}, "
                    f"action={support_plan}, counted_by_storm_this_round="
                    f"{self.coordinator.death_support_resolves_before_storm}, "
                    f"resolution_reason={self.coordinator.death_resolution_reason}, "
                    f"claim_reason={claim_reason}"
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
                setup_fallback = await self._storm_setup_fallback(
                    round_number,
                    "inherited Storm hitter priority was pass-only",
                )
                if setup_fallback is not None:
                    self._pass_streak = 0
                    return setup_fallback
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
            fallback = await self._storm_setup_fallback(
                round_number,
                "Storm hitter decision raised before selecting a card",
            )
            return fallback or self._priority(None)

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

    async def _storm_setup_fallback(self, round_number: int, reason: str) -> Optional[PriorityLine]:
        caster = await self._safe_call(self.combat.get_client_member, None)
        if caster is None:
            logger.info(f"Storm Death Duo Storm setup fallback unavailable: caster unreadable; reason={reason}.")
            return None

        castable = await self._cards(castable=True)
        hand = await self._cards(castable=False)
        caster_owner_id = await self._member_owner_id(caster, -1)
        sharpen = self._first_card(castable, {"Sharpened Blade", "Sharpened"})
        stormblades = self._matching_cards(castable, {"Stormblade", "Storm Blade"}, allow_contains=True)
        galvanic_field = self._first_card(castable, {"Galvanic Field"}, allow_contains=True)

        blade_candidates = []
        if sharpen:
            for stormblade in stormblades:
                blade_candidates.append(("Sharpened Stormblade", stormblade, sharpen))
        for stormblade in stormblades:
            blade_candidates.append(("Stormblade", stormblade, None))

        logger.info(
            f"Storm Death Duo Storm setup fallback check: reason={reason}, "
            f"hand={[card['name'] for card in hand]}, castables={[card['name'] for card in castable]}, "
            f"blade_candidates={[label for label, _, _ in blade_candidates]}, "
            f"galvanic_castable={galvanic_field is not None}."
        )

        for label, base, enchant in blade_candidates:
            duplicate, duplicate_reason = await self._duplicate_effect(
                label,
                caster,
                caster_owner_id,
                base,
                enchant,
                round_number,
            )
            if duplicate:
                logger.info(f"Storm Death Duo Storm setup fallback skipped {label}: {duplicate_reason}.")
                continue
            self._remember_action(label, caster_owner_id, base, enchant, round_number)
            logger.warning(
                f"Storm Death Duo Storm setup fallback selected {label} instead of passing; "
                f"reason={reason}, stack_reason={duplicate_reason}."
            )
            return self._priority(self._named_action(base, TargetType.type_self, enchant_card=enchant))

        if galvanic_field is not None:
            duplicate, duplicate_reason = await self._duplicate_effect(
                "Galvanic Field",
                caster,
                caster_owner_id,
                galvanic_field,
                None,
                round_number,
            )
            if not duplicate:
                self._remember_action("Galvanic Field", caster_owner_id, galvanic_field, None, round_number)
                logger.warning(
                    f"Storm Death Duo Storm setup fallback selected Galvanic Field instead of passing; "
                    f"reason={reason}, active_effect_reason={duplicate_reason}."
                )
                return self._priority(self._named_action(galvanic_field, TargetType.type_self))
            logger.info(f"Storm Death Duo Storm setup fallback skipped Galvanic Field: {duplicate_reason}.")

        return None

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
        bosses = [enemy for enemy in living if enemy["is_boss"]]
        if bosses:
            logger.info(
                f"Storm Death Duo progress AoE blocked: living boss targets remain="
                f"{[boss['name'] for boss in bosses]}. Storm will keep setting up instead of using "
                "a nonlethal progress hit into a boss."
            )
            return None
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
        bosses = [enemy for enemy in living if enemy["is_boss"]]
        if bosses:
            logger.info(
                f"Storm Death Duo Storm failure fallback withheld: living boss targets remain="
                f"{[boss['name'] for boss in bosses]}. A failed setup action may pass, but it will not "
                "fall through into a nonlethal boss hit."
            )
            return None
        if not self._allow_progress_aoe() or round_number < self._max_setup_rounds():
            logger.info(
                f"Storm Death Duo Storm failure fallback withheld: progress_aoe_enabled="
                f"{self._allow_progress_aoe()}, round={round_number}, "
                f"max_setup_rounds={self._max_setup_rounds()}."
            )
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


class SimpleDeathLifeStormSupportCombatProvider(StormDeathDuoDeathSupportCombatProvider):
    def __init__(
        self,
        role: str,
        cast_time: float = 0.2,
        coordinator: Optional[StormDeathDuoRoundCoordinator] = None,
    ):
        super().__init__(cast_time, coordinator or StormDeathDuoRoundCoordinator())
        self.role = role
        self._blade_done = False
        self._feint_done = False

    async def get_relative_round(self, round_number: int) -> Optional[PriorityLine]:
        try:
            return await self._build_simple_priority(round_number)
        except Exception:
            logger.exception(f"Simple DLS {self.role} support decision failed; passing safely.")
            return self._priority(None)

    async def _build_simple_priority(self, round_number: int) -> PriorityLine:
        allies = await self._safe_call(self.combat.get_allies, [])
        enemies = await self._enemy_state()
        living = [enemy for enemy in enemies if enemy["health"] > 0]
        bosses = [enemy for enemy in living if enemy["is_boss"]]
        is_boss_fight = bool(bosses)
        castable = await self._cards(castable=True)
        hand = await self._cards(castable=False)

        logger.info(
            f"Simple DLS {self.role} state: round={round_number}, boss_fight={is_boss_fight}, "
            f"allies={await self._readable_allies(allies)}, enemies={self._readable_enemies(enemies)}, "
            f"hand={[card['name'] for card in hand]}, castables={[card['name'] for card in castable]}, "
            f"blade_done={self._blade_done}, feint_done={self._feint_done}."
        )

        if len(allies) < 2:
            logger.info(
                f"Simple DLS {self.role} waiting: expected both other clients in combat before acting; "
                f"ally_count={len(allies)}."
            )
            return self._priority(None)

        storm_selection = await self._select_storm_ally(allies)
        if storm_selection is None:
            logger.warning(
                f"Simple DLS {self.role} support could not resolve Storm ally; passing to avoid wrong target. "
                f"allies={await self._readable_allies(allies)}."
            )
            return self._priority(None)

        storm, storm_ally_index, storm_owner_id, storm_reason = storm_selection
        best_boss = max(bosses, key=lambda enemy: (enemy["health"], -enemy["index"]), default=None)
        sharpen = self._first_card(castable, {"Sharpened Blade", "Sharpened"})
        potent = self._first_card(castable, {"Potent Trap", "Potent"})
        elemental = self._first_card(castable, {"Elemental Blade", "Tri Blade", "TriBlade"}, allow_contains=True)
        feint = self._first_card(castable, {"Feint"}, allow_contains=True)

        if not self._blade_done:
            if self.role == "death":
                if elemental and sharpen:
                    return await self._select_support_action(
                        round_number,
                        "Sharpened Elemental Blade",
                        elemental,
                        sharpen,
                        storm,
                        storm_owner_id,
                        TargetType.type_ally,
                        storm_ally_index,
                        f"Death first action; Storm target reason={storm_reason}",
                        mark_blade=True,
                    )
                logger.info(
                    "Simple DLS Death waiting for Sharpened Blade + Elemental Blade before first support action."
                )
                return self._priority(None)

            if self.role == "life":
                if elemental:
                    return await self._select_support_action(
                        round_number,
                        "Elemental Blade",
                        elemental,
                        None,
                        storm,
                        storm_owner_id,
                        TargetType.type_ally,
                        storm_ally_index,
                        f"Life first action; Storm target reason={storm_reason}",
                        mark_blade=True,
                    )
                logger.info("Simple DLS Life waiting for normal Elemental Blade before first support action.")
                return self._priority(None)

        if is_boss_fight and not self._feint_done:
            if best_boss is None:
                logger.info(f"Simple DLS {self.role} waiting: boss fight expected but no boss target is readable.")
                return self._priority(None)

            if self.role == "death":
                if feint and potent:
                    return await self._select_support_action(
                        round_number,
                        "Potent Feint",
                        feint,
                        potent,
                        best_boss["member"],
                        best_boss["owner_id"],
                        TargetType.type_enemy,
                        best_boss["index"],
                        "Death second boss action: Potent Trap enhanced Feint on boss",
                        mark_feint=True,
                    )
                logger.info("Simple DLS Death waiting for Feint + Potent Trap for boss round-two support.")
                return self._priority(None)

            if self.role == "life":
                if feint:
                    return await self._select_support_action(
                        round_number,
                        "Feint",
                        feint,
                        None,
                        best_boss["member"],
                        best_boss["owner_id"],
                        TargetType.type_enemy,
                        best_boss["index"],
                        "Life second boss action: normal Feint on boss",
                        mark_feint=True,
                    )
                logger.info("Simple DLS Life waiting for normal Feint for boss round-two support.")
                return self._priority(None)

        logger.info(
            f"Simple DLS {self.role} passing: scripted actions are complete or required cards are unavailable."
        )
        return self._priority(None)

    async def _select_support_action(
        self,
        round_number: int,
        label: str,
        base: Dict[str, Any],
        enchant: Optional[Dict[str, Any]],
        target,
        target_owner_id: int,
        target_type: TargetType,
        target_index: Optional[int],
        reason: str,
        mark_blade: bool = False,
        mark_feint: bool = False,
    ) -> PriorityLine:
        duplicate, duplicate_reason = await self._duplicate_effect(
            label,
            target,
            target_owner_id,
            base,
            enchant,
            round_number,
        )
        if duplicate:
            logger.info(
                f"Simple DLS {self.role} skipped {label}: {duplicate_reason}; marking phase complete."
            )
            if mark_blade:
                self._blade_done = True
            if mark_feint:
                self._feint_done = True
            return self._priority(None)

        self._remember_action(label, target_owner_id, base, enchant, round_number)
        if mark_blade:
            self._blade_done = True
        if mark_feint:
            self._feint_done = True

        logger.info(
            f"Simple DLS {self.role} selected {label}; target={target_type.name}({target_index}), "
            f"reason={reason}, duplicate_check={duplicate_reason}."
        )
        return self._priority(self._named_action(base, target_type, target_index, enchant_card=enchant))


class SimpleDeathLifeStormStormHitterCombatProvider(MirrorLakeCombatProvider):
    def __init__(
        self,
        cast_time: float = 0.2,
        coordinator: Optional[StormDeathDuoRoundCoordinator] = None,
    ):
        super().__init__(cast_time, coordinator or StormDeathDuoRoundCoordinator())
        self._stormblade_done = False
        self._hit_selected = False
        self._last_enemy_roster: Optional[Tuple[int, ...]] = None
        self._last_enemy_roster_change_round = -999

    async def get_relative_round(self, round_number: int) -> Optional[PriorityLine]:
        try:
            return await self._build_simple_priority(round_number)
        except Exception:
            logger.exception("Simple DLS Storm hitter decision failed; passing safely.")
            return self._priority(None)

    async def _build_simple_priority(self, round_number: int) -> PriorityLine:
        allies = await self._safe_call(self.combat.get_allies, [])
        enemies = await self._enemy_state()
        living = [enemy for enemy in enemies if enemy["health"] > 0]
        bosses = [enemy for enemy in living if enemy["is_boss"]]
        is_boss_fight = bool(bosses)
        castable = await self._cards(castable=True)
        hand = await self._cards(castable=False)

        logger.info(
            f"Simple DLS Storm state: round={round_number}, boss_fight={is_boss_fight}, "
            f"ally_count={len(allies)}, enemies={self._readable_enemies(enemies)}, "
            f"hand={[card['name'] for card in hand]}, castables={[card['name'] for card in castable]}, "
            f"stormblade_done={self._stormblade_done}, hit_selected={self._hit_selected}."
        )

        if len(allies) < 2:
            logger.info(
                f"Simple DLS Storm waiting: expected Death and Life in combat before Storm acts; "
                f"ally_count={len(allies)}."
            )
            return self._priority(None)

        epic = self._first_card(castable, {"Epic"})
        sharpen = self._first_card(castable, {"Sharpened Blade", "Sharpened"})
        stormblade = self._first_card(castable, {"Stormblade", "Storm Blade", "Pet - Stormblade"}, allow_contains=True)
        tempest = self._first_card(castable, {"Tempest"}, allow_contains=True, side_board=False)
        storm_lord = self._first_card(castable, {"Storm Lord"}, allow_contains=True)

        if is_boss_fight and not self._stormblade_done:
            if stormblade and sharpen:
                caster = await self._safe_call(self.combat.get_client_member, None)
                caster_owner_id = await self._member_owner_id(caster, -1) if caster is not None else -1
                if caster is not None:
                    duplicate, duplicate_reason = await self._duplicate_effect(
                        "Sharpened Stormblade",
                        caster,
                        caster_owner_id,
                        stormblade,
                        sharpen,
                        round_number,
                    )
                    if duplicate:
                        self._stormblade_done = True
                        logger.info(
                            f"Simple DLS Storm skipped Sharpened Stormblade because it is already active/planned: "
                            f"{duplicate_reason}."
                        )
                    else:
                        self._remember_action("Sharpened Stormblade", caster_owner_id, stormblade, sharpen, round_number)
                        self._stormblade_done = True
                        logger.info(
                            f"Simple DLS Storm selected Sharpened Stormblade on self; "
                            f"duplicate_check={duplicate_reason}."
                        )
                        return self._priority(
                            self._named_action(stormblade, TargetType.type_self, enchant_card=sharpen)
                        )
            else:
                logger.info(
                    "Simple DLS Storm waiting for Sharpened Blade + Stormblade before boss hit round."
                )
                return self._priority(None)

        if self._hit_selected:
            logger.info("Simple DLS Storm passing: scripted hit has already been selected.")
            return self._priority(None)

        roster_hold_reason = await self._roster_hold_reason(round_number, living)
        if roster_hold_reason is not None:
            logger.info(
                f"Simple DLS Storm holding hit: {roster_hold_reason}. "
                "This prevents Tempest/Storm Lord from firing while a nearby enemy may still be pending entry."
            )
            return self._priority(None)

        if is_boss_fight:
            hit = storm_lord or tempest
            hit_label = "Storm Lord" if storm_lord else "Tempest" if tempest else None
        else:
            hit = tempest
            hit_label = "Tempest"

        if hit is None:
            logger.info(
                f"Simple DLS Storm waiting: required hit is not castable. "
                f"boss_fight={is_boss_fight}, StormLord_castable={storm_lord is not None}, "
                f"Tempest_castable={tempest is not None}."
            )
            return self._priority(None)

        enchant = None
        if not hit["enchanted"]:
            if epic is None:
                logger.info(
                    f"Simple DLS Storm waiting: {hit_label} is castable but Epic is not castable, "
                    "and this profile requires Epic-enhanced hits."
                )
                return self._priority(None)
            enchant = epic

        self._hit_selected = True
        logger.info(
            f"Simple DLS Storm selected Epic-enhanced {hit_label}; boss_fight={is_boss_fight}, "
            f"card_already_enchanted={hit['enchanted']}, enchant_used={enchant['name'] if enchant else 'existing enchant'}."
        )
        return self._priority(self._named_action(hit, TargetType.type_enemies, enchant_card=enchant))

    async def _roster_hold_reason(self, round_number: int, living: List[Dict[str, Any]]) -> Optional[str]:
        living_roster = tuple(sorted(enemy["owner_id"] for enemy in living))
        if self._last_enemy_roster != living_roster:
            logger.info(
                f"Simple DLS Storm enemy roster changed: previous={self._last_enemy_roster}, "
                f"current={living_roster}, round={round_number}, enemies={self._readable_enemies(living)}."
            )
            self._last_enemy_roster = living_roster
            self._last_enemy_roster_change_round = round_number

        if len(living) >= 4:
            logger.info(
                f"Simple DLS Storm has full enemy roster count={len(living)}; "
                "not holding Tempest/Storm Lord for pending enemies."
            )
            return None

        if round_number <= 0:
            await asyncio.sleep(1.0)
            refreshed_enemies = await self._enemy_state()
            refreshed_living = [enemy for enemy in refreshed_enemies if enemy["health"] > 0]
            refreshed_roster = tuple(sorted(enemy["owner_id"] for enemy in refreshed_living))
            if refreshed_roster != living_roster:
                logger.info(
                    f"Simple DLS Storm first-round roster changed during short same-turn wait: "
                    f"before={living_roster}, after={refreshed_roster}, enemies={self._readable_enemies(refreshed_living)}. "
                    "Continuing this turn with the refreshed roster instead of passing a full round."
                )
                self._last_enemy_roster = refreshed_roster
                self._last_enemy_roster_change_round = round_number
                return None

            logger.info(
                f"Simple DLS Storm first-round roster stayed stable at count={len(refreshed_living)} "
                "after short same-turn wait; treating as complete and allowing hit."
            )
            self._last_enemy_roster = refreshed_roster
            return None
        if round_number - self._last_enemy_roster_change_round < 1:
            return (
                f"enemy roster changed in round {self._last_enemy_roster_change_round}; waiting one round "
                "for combat membership to stabilize"
            )
        return None
