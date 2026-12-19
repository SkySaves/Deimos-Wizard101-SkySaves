import asyncio
from typing import Any, Dict, List, Optional

from loguru import logger
from wizwalker.extensions.wizsprinter.combat_backends.combat_api import PriorityLine, TargetType

from src.mirror_lake_combat import MirrorLakeCombatProvider
from src.storm_death_duo_combat import StormDeathDuoDeathSupportCombatProvider


SISTER_SANDERSON_TRIO_PROFILE_NAME = "Sister Sanderson Trio Farm"
SISTER_SANDERSON_DEATH_PROFILE_NAME = "Sister Sanderson Death Support"
SISTER_SANDERSON_STORM_PROFILE_NAME = "Sister Sanderson Storm Hitter"
SISTER_SANDERSON_LIFE_PROFILE_NAME = "Sister Sanderson Life Support"


class SisterSandersonRoundCoordinator:
    ROLES = ("death", "storm", "life")

    def __init__(self, enforce_phase_barrier: bool = False):
        self.enforce_phase_barrier = enforce_phase_barrier
        self.completed_phases = {role: set() for role in self.ROLES}

    def publish(self, role: str, phase: int, action: str):
        self.completed_phases[role].add(phase)
        logger.info(
            f"Sister Sanderson coordinator: role={role}, phase={phase + 1}, action={action!r}, "
            f"completed={self.completed_phases}."
        )

    def may_start(self, phase: int) -> bool:
        if not self.enforce_phase_barrier or phase <= 0:
            return True
        return all(phase - 1 in self.completed_phases[role] for role in self.ROLES)

    def cleanup_support_ready(self) -> bool:
        return all(4 in self.completed_phases[role] for role in ("death", "life"))


class SisterSandersonSupportCombatProvider(StormDeathDuoDeathSupportCombatProvider):
    def __init__(
        self,
        role: str,
        cast_time: float = 0.2,
        coordinator: Optional[SisterSandersonRoundCoordinator] = None,
    ):
        super().__init__(cast_time)
        if role not in {"death", "life"}:
            raise ValueError(f"Unsupported Sister Sanderson support role: {role!r}")
        self.role = role
        self.sister_coordinator = coordinator or SisterSandersonRoundCoordinator()
        self.phase = 0

    async def get_relative_round(self, round_number: int) -> Optional[PriorityLine]:
        try:
            return await self._build_priority(round_number)
        except Exception:
            logger.exception(
                f"Sister Sanderson {self.role} decision failed at scripted phase={self.phase + 1}; passing safely."
            )
            return self._priority(None)

    def _unenchanted_card(
        self,
        cards: List[Dict[str, Any]],
        aliases: set[str],
        allow_contains: bool = False,
    ) -> Optional[Dict[str, Any]]:
        return self._first_card(
            [card for card in cards if not card["enchanted"]],
            aliases,
            allow_contains=allow_contains,
        )

    async def _sister_target(self, living: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
        exact = [
            enemy for enemy in living
            if "sistersanderson" in self._normalize_name(enemy["name"])
        ]
        if exact:
            return max(exact, key=lambda enemy: (enemy["is_boss"], enemy["health"], -enemy["index"]))
        bosses = [enemy for enemy in living if enemy["is_boss"]]
        if bosses:
            fallback = max(bosses, key=lambda enemy: (enemy["health"], -enemy["index"]))
            logger.warning(
                "Sister Sanderson name was not readable; using the highest-health boss fallback: "
                f"name={fallback['name']!r}, template_id={fallback['template_id']}, index={fallback['index']}."
            )
            return fallback
        return None

    async def _build_priority(self, round_number: int) -> PriorityLine:
        allies = await self._safe_call(self.combat.get_allies, [])
        enemies = await self._enemy_state()
        living = [enemy for enemy in enemies if enemy["health"] > 0]
        castable = await self._cards(castable=True)
        hand = await self._cards(castable=False)
        logger.info(
            f"Sister Sanderson {self.role} state: game_round={round_number}, scripted_phase={self.phase + 1}, "
            f"ally_count={len(allies)}, allies={await self._readable_allies(allies)}, "
            f"enemies={self._readable_enemies(enemies)}, hand={[card['name'] for card in hand]}, "
            f"castables={[card['name'] for card in castable]}."
        )

        if len(allies) < 2:
            logger.info(
                f"Sister Sanderson {self.role} waits because all three clients are not readable in combat yet."
            )
            return self._priority(None)
        if not self.sister_coordinator.may_start(self.phase):
            logger.info(
                f"Sister Sanderson {self.role} waits at phase={self.phase + 1} for all roles to finish "
                f"phase={self.phase}; completed={self.sister_coordinator.completed_phases}."
            )
            return self._priority(None)

        storm_selection = await self._select_storm_ally(allies)
        if storm_selection is None:
            logger.warning(
                f"Sister Sanderson {self.role} could not identify the Storm ally; refusing an unsafe target."
            )
            return self._priority(None)
        storm, storm_index, storm_owner_id, storm_reason = storm_selection
        sister = await self._sister_target(living)

        sharpen = self._unenchanted_card(castable, {"Sharpened Blade", "Sharpened"})
        potent = self._unenchanted_card(castable, {"Potent Trap", "Potent"})
        feint = self._unenchanted_card(castable, {"Feint"}, allow_contains=True)
        dark_tribute = self._unenchanted_card(
            castable,
            {"Dark Tribute", "Dark Pact"},
            allow_contains=True,
        )
        elemental = self._unenchanted_card(
            castable,
            {"Elemental Blade", "Tri Blade", "TriBlade"},
            allow_contains=True,
        )
        attenuate = self._unenchanted_card(castable, {"Attenuate"}, allow_contains=True)
        balanceblade = self._unenchanted_card(
            castable,
            {"Balanceblade", "Balance Blade", "Balanceblade - Amulet"},
            allow_contains=True,
        )
        star_blade = self._unenchanted_card(
            castable,
            {"Star Blade", "Starblade", "Star Blade - Amulet"},
            allow_contains=True,
        )
        cleanup_target = max(
            living,
            key=lambda enemy: (enemy["is_boss"], enemy["health"], -enemy["index"]),
            default=None,
        )

        if self.role == "death":
            script = (
                ("Potent Feint", feint, potent, sister, TargetType.type_enemy),
                ("Sharpened Dark Tribute", dark_tribute, sharpen, storm, TargetType.type_ally),
                ("Balanceblade prep", balanceblade, None, storm, TargetType.type_ally),
                ("Sirens round hold", None, None, storm, TargetType.type_ally),
                ("Attenuate cleanup", attenuate, None, cleanup_target, TargetType.type_enemy),
            )
        else:
            script = (
                ("Feint", feint, None, sister, TargetType.type_enemy),
                ("Sharpened Elemental Blade", elemental, sharpen, storm, TargetType.type_ally),
                ("Star Blade prep", star_blade, None, storm, TargetType.type_ally),
                ("Sirens round hold", None, None, storm, TargetType.type_ally),
                ("Balanceblade cleanup", balanceblade, None, storm, TargetType.type_ally),
            )

        if self.phase >= len(script):
            logger.info(f"Sister Sanderson {self.role} scripted support is complete; passing safely.")
            return self._priority(None)

        label, base, enchant, target, target_type = script[self.phase]
        if self.phase == 3:
            logger.info(
                f"Sister Sanderson {self.role} holds during the Sirens attack round; "
                "all requested pre-hit support has already been selected."
            )
            self._complete_phase(label)
            return self._priority(None)
        if target is None:
            logger.warning(
                f"Sister Sanderson {self.role} cannot select {label}: required target is unreadable; "
                f"living={self._readable_enemies(living)}."
            )
            return self._priority(None)
        if base is None or (self.phase in {0, 1} and label.startswith(("Potent", "Sharpened")) and enchant is None):
            logger.info(
                f"Sister Sanderson {self.role} waiting for required phase {self.phase + 1} cards: "
                f"action={label!r}, base_available={base is not None}, enchant_available={enchant is not None}."
            )
            return self._priority(None)

        if target_type == TargetType.type_enemy:
            target_index = target["index"]
            target_member = target["member"]
            target_owner_id = target["owner_id"]
            target_reason = f"Sister target name={target['name']!r}, boss={target['is_boss']}"
        else:
            target_index = storm_index
            target_member = storm
            target_owner_id = storm_owner_id
            target_reason = storm_reason

        duplicate, duplicate_reason = await self._duplicate_effect(
            label,
            target_member,
            target_owner_id,
            base,
            enchant,
            round_number,
        )
        if duplicate:
            logger.info(
                f"Sister Sanderson {self.role} phase {self.phase + 1} already resolved: "
                f"action={label!r}, reason={duplicate_reason}."
            )
            self._complete_phase(label)
            return self._priority(None)

        self._remember_action(label, target_owner_id, base, enchant, round_number)
        logger.info(
            f"Sister Sanderson {self.role} selected phase {self.phase + 1}: {label}; "
            f"target={target_type.name}({target_index}), target_reason={target_reason}, "
            f"duplicate_check={duplicate_reason}."
        )
        self._complete_phase(label)
        return self._priority(
            self._named_action(base, target_type, target_index, enchant_card=enchant)
        )

    def _complete_phase(self, label: str):
        completed_phase = self.phase
        self.sister_coordinator.publish(self.role, completed_phase, label)
        self.phase += 1


class SisterSandersonStormCombatProvider(MirrorLakeCombatProvider):
    def __init__(
        self,
        cast_time: float = 0.2,
        coordinator: Optional[SisterSandersonRoundCoordinator] = None,
    ):
        super().__init__(cast_time)
        self.sister_coordinator = coordinator or SisterSandersonRoundCoordinator()
        self.phase = 0

    async def get_relative_round(self, round_number: int) -> Optional[PriorityLine]:
        try:
            return await self._build_priority(round_number)
        except Exception:
            logger.exception(
                f"Sister Sanderson Storm decision failed at scripted phase={self.phase + 1}; passing safely."
            )
            return self._priority(None)

    def _unenchanted_card(
        self,
        cards: List[Dict[str, Any]],
        aliases: set[str],
        allow_contains: bool = False,
    ) -> Optional[Dict[str, Any]]:
        return self._first_card(
            [card for card in cards if not card["enchanted"]],
            aliases,
            allow_contains=allow_contains,
        )

    async def _build_priority(self, round_number: int) -> PriorityLine:
        allies = await self._safe_call(self.combat.get_allies, [])
        enemies = await self._enemy_state()
        living = [enemy for enemy in enemies if enemy["health"] > 0]
        castable = await self._cards(castable=True)
        hand = await self._cards(castable=False)
        logger.info(
            f"Sister Sanderson Storm state: game_round={round_number}, scripted_phase={self.phase + 1}, "
            f"ally_count={len(allies)}, enemies={self._readable_enemies(enemies)}, "
            f"hand={[card['name'] for card in hand]}, castables={[card['name'] for card in castable]}."
        )

        if len(allies) < 2:
            logger.info("Sister Sanderson Storm waits because Death and Life are not both readable in combat.")
            return self._priority(None)
        if not self.sister_coordinator.may_start(self.phase):
            logger.info(
                f"Sister Sanderson Storm waits at phase={self.phase + 1} for all roles to finish "
                f"phase={self.phase}; completed={self.sister_coordinator.completed_phases}."
            )
            return self._priority(None)

        if self.phase <= 1:
            unenchanted_blade = self._unenchanted_card(
                castable,
                {"Stormblade", "Storm Blade", "Pet - Stormblade"},
                allow_contains=True,
            )
            sharpen = self._unenchanted_card(castable, {"Sharpened Blade", "Sharpened"})
            enchant = sharpen if self.phase == 0 else None
            label = "Sharpened Stormblade" if self.phase == 0 else "Stormblade"
            if unenchanted_blade is None or (self.phase == 0 and sharpen is None):
                logger.info(
                    f"Sister Sanderson Storm waiting for phase {self.phase + 1} {label}: "
                    f"Stormblade_available={unenchanted_blade is not None}, "
                    f"Sharpened_available={sharpen is not None}."
                )
                return self._priority(None)
            caster = await self._safe_call(self.combat.get_client_member, None)
            if caster is None:
                logger.warning("Sister Sanderson Storm could not read its combat member for self-targeted blade.")
                return self._priority(None)
            owner_id = await self._member_owner_id(caster, -1)
            duplicate, duplicate_reason = await self._duplicate_effect(
                label,
                caster,
                owner_id,
                unenchanted_blade,
                enchant,
                round_number,
            )
            if duplicate:
                logger.info(f"Sister Sanderson Storm {label} already active/planned: {duplicate_reason}.")
                self._complete_phase(label)
                return self._priority(None)
            self._remember_action(label, owner_id, unenchanted_blade, enchant, round_number)
            logger.info(
                f"Sister Sanderson Storm selected phase {self.phase + 1}: {label} on self; "
                f"duplicate_check={duplicate_reason}."
            )
            self._complete_phase(label)
            return self._priority(
                self._named_action(unenchanted_blade, TargetType.type_self, enchant_card=enchant)
            )

        if self.phase == 2:
            logger.info(
                "Sister Sanderson Storm deliberately passes the additional preparation round while Death "
                "casts Balanceblade and Life casts Star Blade."
            )
            self._complete_phase("Additional blade preparation pass")
            return self._priority(None)

        if self.phase == 3:
            return await self._sirens_round(castable)

        return await self._cleanup_round(castable, living)

    async def _sirens_round(self, castable: List[Dict[str, Any]]) -> PriorityLine:
        sirens = self._first_card(castable, {"Sirens"}, allow_contains=True)
        stormzilla = self._first_card(
            castable,
            {"Stormzilla", "Stormzilla Treasure Card"},
            allow_contains=True,
        )
        epics = [
            card for card in castable
            if not card["enchanted"] and card["normalized"] == self._normalize_name("Epic")
        ]
        if sirens is None:
            logger.info("Sister Sanderson Storm waiting for Sirens in scripted attack phase.")
            return self._priority(None)

        sirens_needs_epic = not sirens["enchanted"]
        stormzilla_needs_epic = stormzilla is not None and not stormzilla["enchanted"]
        needed_epics = int(sirens_needs_epic) + int(stormzilla_needs_epic)
        logger.info(
            f"Sister Sanderson Storm attack preparation: Sirens_enchanted={sirens['enchanted']}, "
            f"Stormzilla_present={stormzilla is not None}, "
            f"Stormzilla_enchanted={None if stormzilla is None else stormzilla['enchanted']}, "
            f"Epic_count={len(epics)}, Epic_needed_for_both={needed_epics}."
        )
        if sirens_needs_epic and not epics:
            logger.info("Sister Sanderson Storm will not cast unenchanted Sirens; waiting for Epic.")
            return self._priority(None)

        if stormzilla_needs_epic and len(epics) >= needed_epics:
            logger.info(
                "Sister Sanderson Storm pre-enchanting Stormzilla with Epic before selecting Sirens."
            )
            await asyncio.wait_for(
                epics[0]["card"].cast(stormzilla["card"], sleep_time=self.cast_time),
                timeout=5.0,
            )
            await asyncio.sleep(0.25)
            castable = await self._cards(castable=True)
            sirens = self._first_card(castable, {"Sirens"}, allow_contains=True)
            epics = [
                card for card in castable
                if not card["enchanted"] and card["normalized"] == self._normalize_name("Epic")
            ]
            logger.info(
                f"Sister Sanderson Storm Stormzilla Epic preparation completed; "
                f"remaining_Epic_count={len(epics)}, refreshed_Sirens_present={sirens is not None}."
            )
        elif stormzilla_needs_epic:
            logger.warning(
                "Sister Sanderson Storm cannot pre-enchant Stormzilla this round because only enough Epic "
                "copies are available for Sirens; Sirens remains the required priority."
            )

        if sirens is None:
            logger.warning("Sister Sanderson Storm lost Sirens after hand refresh; retrying next round safely.")
            return self._priority(None)
        epic = None if sirens["enchanted"] else (epics[0] if epics else None)
        if not sirens["enchanted"] and epic is None:
            logger.warning("Sister Sanderson Storm has no remaining Epic for Sirens after preparation; retrying.")
            return self._priority(None)
        logger.info(
            f"Sister Sanderson Storm selected Epic-enhanced Sirens; existing_enchant={sirens['enchanted']}, "
            f"new_enchant={None if epic is None else epic['name']}."
        )
        self._complete_phase("Epic Sirens")
        return self._priority(self._named_action(sirens, TargetType.type_enemies, enchant_card=epic))

    async def _cleanup_round(
        self,
        castable: List[Dict[str, Any]],
        living: List[Dict[str, Any]],
    ) -> PriorityLine:
        if not living:
            logger.info("Sister Sanderson Storm cleanup sees no living enemies; passing while combat resolves.")
            return self._priority(None)
        if self.sister_coordinator.enforce_phase_barrier:
            for _ in range(20):
                if self.sister_coordinator.cleanup_support_ready():
                    break
                await asyncio.sleep(0.1)
            if not self.sister_coordinator.cleanup_support_ready():
                logger.info(
                    "Sister Sanderson Storm waits before Stormzilla because post-Sirens support is not "
                    f"ready: Death_Attenuate={4 in self.sister_coordinator.completed_phases['death']}, "
                    f"Life_Balanceblade={4 in self.sister_coordinator.completed_phases['life']}, "
                    f"completed={self.sister_coordinator.completed_phases}."
                )
                return self._priority(None)
            logger.info(
                "Sister Sanderson coordinated cleanup is ready: Death selected Attenuate and Life selected "
                "Balanceblade before Storm's Stormzilla."
            )

        stormzilla = self._first_card(
            castable,
            {"Stormzilla", "Stormzilla Treasure Card"},
            allow_contains=True,
        )
        sirens = self._first_card(castable, {"Sirens"}, allow_contains=True)
        epic = self._first_card(castable, {"Epic"})
        target = max(living, key=lambda enemy: (enemy["is_boss"], enemy["health"], -enemy["index"]))
        selected = stormzilla
        target_type = TargetType.type_enemy
        target_index = target["index"]
        label = f"Stormzilla cleanup on {target['name']}"
        if selected is None and sirens is not None:
            selected = sirens
            target_type = TargetType.type_enemies
            target_index = None
            label = "Sirens fallback because Stormzilla is unavailable"
            logger.warning(
                "Sister Sanderson Storm could not find castable Stormzilla after cleanup support; "
                "falling back to Sirens rather than stalling."
            )
        if selected is None:
            logger.warning(
                f"Sister Sanderson Storm cleanup has living enemies but no castable cleanup hit; "
                f"living={self._readable_enemies(living)}."
            )
            return self._priority(None)
        enchant = None if selected["enchanted"] else epic
        if not selected["enchanted"] and enchant is None:
            logger.info(f"Sister Sanderson Storm cleanup waits for Epic before {label}.")
            return self._priority(None)
        logger.info(
            f"Sister Sanderson Storm selected {label}; living_count={len(living)}, "
            f"already_enchanted={selected['enchanted']}, enchant={None if enchant is None else enchant['name']}."
        )
        self._complete_phase(label)
        return self._priority(
            self._named_action(selected, target_type, target_index, enchant_card=enchant)
        )

    def _complete_phase(self, label: str):
        completed_phase = self.phase
        self.sister_coordinator.publish("storm", completed_phase, label)
        self.phase += 1
