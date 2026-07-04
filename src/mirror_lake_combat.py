import asyncio
import re
from typing import Any, Dict, List, Optional, Tuple

from loguru import logger
from wizwalker import Client, Keycode, XYZ
from wizwalker.combat import CombatCard, CombatMember
from wizwalker.memory.memory_objects.enums import HangingDisposition, SpellEffects
from wizwalker.extensions.wizsprinter.wiz_navigator import toZone
from wizwalker.extensions.wizsprinter.sprinty_combat import SprintyCombat
from wizwalker.extensions.wizsprinter.combat_backends.backend_base import BaseCombatBackend
from wizwalker.extensions.wizsprinter.combat_backends.combat_api import (
    Move,
    MoveConfig,
    NamedSpell,
    PriorityLine,
    SpellType,
    TargetData,
    TargetType,
    TemplateSpell,
)
from src.combat_math import base_damage_calculation_from_id
from src.combat_objects import school_to_str
from src.teleport_math import calc_Distance
from src.paths import (
    dungeon_recall_path,
    quest_name_path,
    teleport_mark_recall_path,
    teleport_mark_recall_timer_path,
)
from src.sprinty_client import SprintyClient
from src.utils import click_window_by_path, get_window_from_path, is_visible_by_path, use_potion


MIRROR_LAKE_BALANCE_PROFILE_NAME = "Mirror Lake Balance Support"
MIRROR_LAKE_STORM_PROFILE_NAME = "Mirror Lake Storm Hitter"
MIRROR_LAKE_DUO_PROFILE_NAME = "Mirror Lake Duo Farm"

TEMPEST_DAMAGE_PER_PIP = 80
EPIC_DAMAGE_BONUS = 300
UNSTOPPABLE_FALLBACK_PIERCE = 10
STORM_LORD_DAMAGE = 690
STORM_SCHOOL_ID = 83375795
MYTH_SCHOOL_ID = 2448141
UNIVERSAL_SCHOOL_ID = 80289
MIRROR_LAKE_HEALTH_WISP_THRESHOLD = 0.90
MIRROR_LAKE_HEALTH_WISP_SCAN_RADIUS = 1400.0
MIRROR_LAKE_HEALTH_WISP_TIMEOUT_SECONDS = 3.0
MIRROR_LAKE_SAVANNAH_ZONE = "Zafaria/ZF_Z03_Savannah"
MIRROR_LAKE_HUB_ZONE = "Zafaria/ZF_Z00_Hub"
MIRROR_LAKE_ENTRANCE_ZONE = "Zafaria/ZF_Z11_Mirror_Lake"
MIRROR_LAKE_MOUNTAIN_ZONE = "Zafaria/ZF_Z12_Shining_Mountain"
MIRROR_LAKE_DRAINED_ZONE = "Zafaria/ZF_Z13_Mirror_Lake_Drained"
MIRROR_LAKE_DUNGEON_ZONES = {
    MIRROR_LAKE_ENTRANCE_ZONE,
    MIRROR_LAKE_MOUNTAIN_ZONE,
    MIRROR_LAKE_DRAINED_ZONE,
}
MIRROR_LAKE_ROUTE_ZONES = {
    "ZF-TseTse-Main-R11-Boss": MIRROR_LAKE_ENTRANCE_ZONE,
    "ZF-Elephant-Spectral-Guardian-R11": MIRROR_LAKE_MOUNTAIN_ZONE,
    "ZF-Goliath-R11-Boss-03": MIRROR_LAKE_DRAINED_ZONE,
    "ZF-Spider-Model-Starburst-R11": MIRROR_LAKE_DRAINED_ZONE,
}
MIRROR_LAKE_MOUNTAIN_TRANSITION = XYZ(-4030.483154296875, 4113.79931640625, -1121.250244140625)
MIRROR_LAKE_DRAINED_APPROACH = XYZ(109.60980224609375, 8678.4228515625, 285.8439025878906)
MIRROR_LAKE_DRAINED_TRANSITION = XYZ(97.54373931884766, 7932.9189453125, 408.73193359375)
MIRROR_LAKE_FINAL_EXIT = XYZ(-3305.49072265625, 1442.46533203125, -1434.204345703125)
MIRROR_LAKE_SAVANNAH_TRANSITION = XYZ(-1848.57177734375, 3725.980712890625, -901.6932373046875)
MIRROR_LAKE_SAVANNAH_HEALTH_WAYPOINTS = [
    ("gate-interior", XYZ(26000.0, 3950.0, 500.0)),
    ("upper-savannah", XYZ(21000.0, 3650.0, 410.0)),
    ("mid-upper-savannah", XYZ(15500.0, 3300.0, 310.0)),
    ("central-savannah", XYZ(10000.0, 2950.0, 205.0)),
    ("lower-savannah", XYZ(4300.0, 2550.0, 90.0)),
    ("zeke-safe-anchor", XYZ(-1373.78564453125, 2236.523193359375, 2.405609130859375)),
]
MIRROR_LAKE_SIGIL_APPROACH = XYZ(3147.859130859375, 2730.8388671875, -956.4193725585938)
MIRROR_LAKE_SIGIL_INTERACT = XYZ(3099.017578125, 2102.015380859375, -1069.771240234375)
MIRROR_LAKE_SIGIL_POPUP_PATH = ["WorldView", "NPCRangeWin", "imgBackground"]
MIRROR_LAKE_MARK_BUTTON_PATH = ["WorldView", "windowHUD", "compassAndTeleporterButtons", "MarkButton"]
MIRROR_LAKE_RESUME_BUTTON_PATHS = [
    ["MessageBoxModalWindow", "messageBoxBG", "messageBoxLayout", "AdjustmentWindow", "Layout", "rightButton"],
    ["MessageBoxModalWindow", "messageBoxBG", "messageBoxLayout", "AdjustmentWindow", "Layout", "leftButton"],
    ["MessageBoxModalWindow", "messageBoxBG", "messageBoxLayout", "AdjustmentWindow", "Layout", "centerButton"],
]

BLADE_EFFECT_TYPES = {
    SpellEffects.modify_outgoing_damage,
    SpellEffects.modify_outgoing_damage_flat,
}
TRAP_EFFECT_TYPES = {
    SpellEffects.modify_incoming_damage,
    SpellEffects.modify_incoming_damage_flat,
    SpellEffects.modify_incoming_damage_over_time,
}


class MirrorLakeRoundCoordinator:
    def __init__(self, fight_entity_name: str = ""):
        self.fight_entity_name = fight_entity_name
        normalized_fight = re.sub(r"[^a-z0-9]", "", fight_entity_name.casefold())
        self.is_tse_tse_fight = "tsetsemainr11boss" in normalized_fight
        self.is_elephant_guardian_fight = (
            "elephantspectralguardian" in normalized_fight
        )
        self.is_all_storm_goliath_fight = (
            "goliathr11boss03" in normalized_fight
        )
        self.fight_number = (
            1 if self.is_tse_tse_fight
            else 2 if self.is_elephant_guardian_fight
            else 3 if self.is_all_storm_goliath_fight
            else 4 if "spidermodelstarburstr11" in normalized_fight
            else None
        )
        self.storm_round = -1
        self.storm_can_kill = False
        self.balance_round = -1
        self.balance_action: Optional[Dict[str, Any]] = None

    def publish_storm_plan(self, round_number: int, can_kill: bool):
        self.storm_round = round_number
        self.storm_can_kill = can_kill

    def storm_still_needs_setup(self, round_number: int) -> bool:
        return self.storm_round not in {round_number, round_number - 1} or not self.storm_can_kill

    def publish_balance_action(self, round_number: int, action: Dict[str, Any]):
        self.balance_round = round_number
        self.balance_action = action

    def current_balance_action(self, round_number: int) -> Optional[Dict[str, Any]]:
        if self.balance_round != round_number:
            return None
        return self.balance_action


async def verify_mirror_lake_baobab_marks(
    clients: List[Client],
    attempt_set: bool = True,
    context: str = "pre-run",
    require_recall_usable: bool = True,
) -> bool:
    results: Dict[str, Dict[str, Any]] = {}
    for client in clients:
        zone = await client.zone_name()
        required = bool(
            getattr(client, "mirror_lake_heal_between_fights", True)
            and getattr(client, "mirror_lake_savannah_health_fallback_enabled", True)
        )
        mark_set_attempt = False
        mark_click_succeeded = False

        async def control_state(path) -> Dict[str, Any]:
            window = await get_window_from_path(client.root_window, path)
            if not window:
                return {"exists": False, "visible": False, "grayed": None}
            try:
                visible = bool(await window.is_visible())
            except Exception:
                visible = False
            try:
                grayed = bool(await window.is_control_grayed())
            except Exception:
                grayed = None
            return {"exists": True, "visible": visible, "grayed": grayed}

        if required and attempt_set and zone == MIRROR_LAKE_HUB_ZONE:
            mark_state = await control_state(MIRROR_LAKE_MARK_BUTTON_PATH)
            mark_set_attempt = True
            if mark_state["visible"] and mark_state["grayed"] is not True:
                try:
                    await click_window_by_path(client, MIRROR_LAKE_MARK_BUTTON_PATH)
                    mark_click_succeeded = True
                    await asyncio.sleep(1.0)
                except Exception:
                    logger.exception(
                        f"Mirror Lake Baobab mark set attempt failed for {client.title}; context={context!r}."
                    )
            else:
                logger.warning(
                    f"Mirror Lake Baobab mark set skipped for {client.title}; context={context!r}, "
                    f"mark_state={mark_state}."
                )

        recall_state = await control_state(teleport_mark_recall_path)
        mark_refresh_succeeded = bool(
            zone == MIRROR_LAKE_HUB_ZONE and mark_click_succeeded
        )
        mark_refresh_uncertain = bool(
            mark_refresh_succeeded
            and (
                not recall_state["visible"]
                or recall_state["grayed"] is not False
            )
        )
        recall_verified_for_departure = bool(
            not required
            or (
                zone == MIRROR_LAKE_HUB_ZONE
                and (not attempt_set or mark_click_succeeded)
                and recall_state["exists"]
                and recall_state["visible"]
                and recall_state["grayed"] is False
            )
        )
        verified = bool(
            recall_verified_for_departure
            if require_recall_usable
            else (not required or mark_refresh_succeeded)
        )
        client.mirror_lake_baobab_recall_verified_for_departure = (
            recall_verified_for_departure if require_recall_usable else None
        )
        client.mirror_lake_baobab_mark_refresh_attempted = mark_set_attempt
        client.mirror_lake_baobab_mark_refresh_succeeded = mark_refresh_succeeded
        client.mirror_lake_baobab_mark_refresh_uncertain = mark_refresh_uncertain
        client.mirror_lake_baobab_mark_verified = verified
        results[client.title] = {
            "zone": zone,
            "inside_active_dungeon": zone in MIRROR_LAKE_DUNGEON_ZONES,
            "already_in_baobab_hub": zone == MIRROR_LAKE_HUB_ZONE,
            "required": required,
            "verified": verified,
            "require_recall_usable": require_recall_usable,
            "recall_verified_for_departure": recall_verified_for_departure,
            "recall_visible": recall_state["visible"],
            "recall_grayed": recall_state["grayed"],
            "mark_set_attempt": mark_set_attempt,
            "mark_click_succeeded": mark_click_succeeded,
            "mark_refresh_succeeded": mark_refresh_succeeded,
            "mark_refresh_uncertain": mark_refresh_uncertain,
            "destination_confirmed_by_hub_mark_click": mark_refresh_succeeded,
            "refresh_failure_fatal": bool(require_recall_usable and not verified),
        }
        log_level = "INFO" if verified and not mark_refresh_uncertain else "WARNING" if verified else "ERROR"
        logger.log(
            log_level,
            f"Mirror Lake Baobab mark validation: context={context!r}, client={client.title}, "
            f"Baobab_mark_required={required}, Baobab_mark_verified={verified}, "
            f"inside_active_dungeon={zone in MIRROR_LAKE_DUNGEON_ZONES}, "
            f"already_in_Baobab_hub={zone == MIRROR_LAKE_HUB_ZONE}, "
            f"Recall_usability_required={require_recall_usable}, "
            f"Recall_verified_for_departure={recall_verified_for_departure}, "
            f"Recall_visible={recall_state['visible']}, Recall_grayed={recall_state['grayed']}, "
            f"mark_set_attempt={mark_set_attempt}, mark_click_succeeded={mark_click_succeeded}, "
            f"mark_refresh_succeeded={mark_refresh_succeeded}, "
            f"mark_refresh_uncertain={mark_refresh_uncertain}, "
            f"grayed_Recall_in_hub_nonfatal="
            f"{zone == MIRROR_LAKE_HUB_ZONE and not require_recall_usable and recall_state['grayed'] is True}, "
            f"refresh_failure_fatal={require_recall_usable and not verified}, "
            f"route_allowed={verified}, zone={zone!r}."
        )

    all_verified = all(result["verified"] for result in results.values())
    any_uncertain = any(result["mark_refresh_uncertain"] for result in results.values())
    logger.log(
        "WARNING" if all_verified and any_uncertain else "INFO" if all_verified else "ERROR",
        f"Mirror Lake Baobab mark validation summary: context={context!r}, "
        f"all_verified={all_verified}, any_refresh_uncertain={any_uncertain}, results={results}."
    )
    return all_verified


async def mirror_lake_return_to_active_dungeon(
    clients: List[Client],
    original_zones: Dict[str, str],
    saved_route_step: str,
    saved_quests: Optional[Dict[str, Dict[str, Any]]] = None,
    emergency_combat_handler=None,
) -> bool:
    def is_mirror_lake_zone(zone: Optional[str]) -> bool:
        return isinstance(zone, str) and (
            zone in MIRROR_LAKE_DUNGEON_ZONES
            or (zone.startswith("Zafaria/") and "mirror_lake" in zone.casefold())
        )

    async def resolve_emergency_combat(location_label: str):
        if emergency_combat_handler is None:
            return
        if any([await client.in_battle() for client in clients]):
            await emergency_combat_handler(location_label)

    async def wait_for_valid_dungeon_zone(client: Client, timeout: float = 20.0) -> bool:
        deadline = asyncio.get_running_loop().time() + timeout
        last_zone = object()
        while asyncio.get_running_loop().time() < deadline:
            await resolve_emergency_combat("Return to Dungeon zone wait")
            zone = await client.zone_name()
            if zone != last_zone:
                logger.info(
                    f"Mirror Lake return zone poll for {client.title}: zone={zone!r}, "
                    f"loading={await client.is_loading()}, saved_route_step={saved_route_step!r}."
                )
                last_zone = zone
            if is_mirror_lake_zone(zone):
                logger.info(
                    f"Mirror Lake Return to Dungeon accepted for client={client.title}; returned_zone={zone!r}, "
                    f"valid_mirror_lake_zone=True, exact_saved_zone="
                    f"{zone == original_zones.get(client.title)!r}, saved_route_step={saved_route_step!r}."
                )
                return True
            await asyncio.sleep(0.4)
        return False

    async def wait_for_zone(client: Client, destination: str, timeout: float = 20.0) -> bool:
        deadline = asyncio.get_running_loop().time() + timeout
        last_zone = object()
        while asyncio.get_running_loop().time() < deadline:
            await resolve_emergency_combat("saved-step zone restoration")
            zone = await client.zone_name()
            if zone != last_zone:
                logger.debug(
                    f"Mirror Lake saved-step zone poll for {client.title}: zone={zone!r}, "
                    f"destination={destination!r}, loading={await client.is_loading()}."
                )
                last_zone = zone
            if zone == destination:
                return True
            await asyncio.sleep(0.3)
        return False

    async def cross_transition(client: Client, position: XYZ, destination: str, label: str) -> bool:
        for attempt in range(1, 4):
            logger.info(
                f"Mirror Lake saved-step restore for {client.title}: transition={label}, attempt={attempt}/3, "
                f"from_zone={await client.zone_name()!r}, destination={destination!r}, position={position}."
            )
            await client.teleport(position)
            if await wait_for_zone(client, destination, timeout=8.0):
                return True
        logger.error(
            f"Mirror Lake saved-step restore transition failed for {client.title}: transition={label}, "
            f"current_zone={await client.zone_name()!r}, destination={destination!r}."
        )
        return False

    async def restore_saved_step(client: Client) -> bool:
        target_zone = MIRROR_LAKE_ROUTE_ZONES.get(
            saved_route_step,
            original_zones.get(client.title, ""),
        )
        current_zone = await client.zone_name()
        if not is_mirror_lake_zone(current_zone):
            logger.error(
                f"Mirror Lake cannot restore saved step for {client.title}: current_zone={current_zone!r} "
                "is not a valid Mirror Lake dungeon zone."
            )
            return False
        if not target_zone or current_zone == target_zone:
            logger.info(
                f"Mirror Lake saved route step restored for {client.title}; saved_route_step={saved_route_step!r}, "
                f"zone={current_zone!r}, movement_required=False."
            )
            return True

        logger.info(
            f"Mirror Lake route state=RESTORING_SAVED_STEP client={client.title}; "
            f"saved_route_step={saved_route_step!r}, returned_zone={current_zone!r}, target_zone={target_zone!r}."
        )
        if current_zone == MIRROR_LAKE_ENTRANCE_ZONE and target_zone in {
            MIRROR_LAKE_MOUNTAIN_ZONE,
            MIRROR_LAKE_DRAINED_ZONE,
        }:
            if not await cross_transition(
                client,
                MIRROR_LAKE_MOUNTAIN_TRANSITION,
                MIRROR_LAKE_MOUNTAIN_ZONE,
                "entrance-to-shining-mountain",
            ):
                return False
            current_zone = MIRROR_LAKE_MOUNTAIN_ZONE

        if current_zone == MIRROR_LAKE_MOUNTAIN_ZONE and target_zone == MIRROR_LAKE_DRAINED_ZONE:
            logger.info(
                f"Mirror Lake saved-step restore for {client.title}: moving to drained-lake approach "
                f"at {MIRROR_LAKE_DRAINED_APPROACH}."
            )
            await client.teleport(MIRROR_LAKE_DRAINED_APPROACH)
            await asyncio.sleep(0.5)
            if not await cross_transition(
                client,
                MIRROR_LAKE_DRAINED_TRANSITION,
                MIRROR_LAKE_DRAINED_ZONE,
                "shining-mountain-to-drained-lake",
            ):
                return False
            current_zone = MIRROR_LAKE_DRAINED_ZONE

        if current_zone != target_zone:
            logger.error(
                f"Mirror Lake saved-step restore has no safe backward/skip route for {client.title}; "
                f"current_zone={current_zone!r}, target_zone={target_zone!r}, "
                f"saved_route_step={saved_route_step!r}."
            )
            return False

        logger.info(
            f"Mirror Lake saved route step restored for {client.title}; saved_route_step={saved_route_step!r}, "
            f"zone={current_zone!r}, movement_required=True."
        )
        return True

    async def resume_from_hud(client: Client) -> bool:
        await resolve_emergency_combat("before Return to Dungeon HUD action")
        current_zone = await client.zone_name()
        if is_mirror_lake_zone(current_zone):
            logger.info(
                f"Mirror Lake Return to Dungeon skipped for {client.title}: already in active dungeon zone "
                f"{current_zone!r}."
            )
            return True
        visible = await is_visible_by_path(client, dungeon_recall_path)
        logger.info(
            f"Mirror Lake Return to Dungeon / Teleport to Mirror Lake button "
            f"detected={visible} for {client.title} in zone={current_zone!r}."
        )
        if not visible:
            return False
        logger.info(
            f"Mirror Lake route state=RETURNING_TO_DUNGEON; clicking bottom-right Return/Teleport "
            f"for {client.title}, saved_route_step={saved_route_step!r}."
        )
        await click_window_by_path(client, dungeon_recall_path)
        if await wait_for_valid_dungeon_zone(client):
            return True
        logger.error(
            f"Mirror Lake bottom-right return timed out for {client.title}; "
            f"current_zone={await client.zone_name()!r}, accepted_zones={sorted(MIRROR_LAKE_DUNGEON_ZONES)}."
        )
        return False

    async def readable_window_text(window) -> str:
        values = []
        try:
            text = await window.maybe_text()
            if text:
                values.append(text)
        except Exception:
            pass
        try:
            for child in await window.children():
                child_text = await readable_window_text(child)
                if child_text:
                    values.append(child_text)
        except Exception:
            pass
        return " ".join(values)

    async def resume_from_sigil(client: Client) -> bool:
        current_zone = await client.zone_name()
        if is_mirror_lake_zone(current_zone):
            return True
        if not isinstance(current_zone, str) or not current_zone.startswith("Zafaria/"):
            logger.error(
                f"Mirror Lake sigil Resume fallback refused for {client.title} from zone={current_zone!r}; "
                "cross-world navigator fallback may send END, which this route forbids."
            )
            return False
        if current_zone != MIRROR_LAKE_HUB_ZONE:
            result = await asyncio.wait_for(toZone([client], MIRROR_LAKE_HUB_ZONE), timeout=35.0)
            if result != 0 or await client.zone_name() != MIRROR_LAKE_HUB_ZONE:
                logger.error(
                    f"Mirror Lake sigil Resume fallback could not reach Baobab for {client.title}; "
                    f"zone={await client.zone_name()!r}, result={result}."
                )
                return False

        logger.info(
            f"Mirror Lake route state=RETURNING_TO_DUNGEON; bottom-right return unavailable for "
            f"{client.title}, checking sigil Resume only. Fresh entry will not be clicked."
        )
        await client.teleport(MIRROR_LAKE_SIGIL_APPROACH)
        await asyncio.sleep(1.5)
        await client.teleport(MIRROR_LAKE_SIGIL_INTERACT)
        await asyncio.sleep(1.0)
        popup_visible = await is_visible_by_path(client, MIRROR_LAKE_SIGIL_POPUP_PATH)
        logger.info(f"Mirror Lake sigil interaction detected={popup_visible} for {client.title}.")
        if not popup_visible:
            return False

        hub_zone = await client.zone_name()
        await client.send_key(Keycode.X, 0.1)
        await asyncio.sleep(1.0)
        if await client.zone_name() != hub_zone:
            return await wait_for_valid_dungeon_zone(client)

        for path in MIRROR_LAKE_RESUME_BUTTON_PATHS:
            window = await get_window_from_path(client.root_window, path)
            if not window or not await window.is_visible():
                continue
            button_text = await readable_window_text(window)
            normalized = re.sub(r"[^a-z0-9]", "", button_text.casefold())
            is_resume = any(keyword in normalized for keyword in ("resume", "continue", "return"))
            logger.info(
                f"Mirror Lake sigil button inspected for {client.title}: path={path}, "
                f"text={button_text!r}, resume_match={is_resume}."
            )
            if not is_resume:
                logger.warning(
                    f"Mirror Lake fresh sigil entry detected or button text was uncertain for {client.title}; "
                    f"skipping button because active dungeon Resume is required."
                )
                continue
            logger.info(f"Mirror Lake clicking sigil Resume for {client.title}; path={path}.")
            await click_window_by_path(client, path)
            return await wait_for_valid_dungeon_zone(client)

        logger.error(f"Mirror Lake sigil Resume was not detected for {client.title}; fresh entry was not used.")
        return False

    logger.info(
        f"Mirror Lake route state=RETURNING_TO_DUNGEON; saved_route_step={saved_route_step!r}, "
        f"expected_zones={original_zones}."
    )
    hud_results = await asyncio.gather(*(resume_from_hud(client) for client in clients))
    unresolved = [client for client, resumed in zip(clients, hud_results) if not resumed]
    if unresolved:
        logger.warning(
            f"Mirror Lake bottom-right return did not resolve clients={[client.title for client in unresolved]}; "
            f"trying bounded sigil Resume fallback."
        )
        sigil_results = await asyncio.gather(*(resume_from_sigil(client) for client in unresolved))
        if not all(sigil_results):
            logger.error(
                f"Mirror Lake return/resume failed; saved_route_step={saved_route_step!r}, "
                f"failed_clients={[client.title for client, result in zip(unresolved, sigil_results) if not result]}."
            )
            return False

    restore_results = await asyncio.gather(*(restore_saved_step(client) for client in clients))
    if not all(restore_results):
        logger.error(
            f"Mirror Lake returned to the active dungeon but could not restore saved_route_step="
            f"{saved_route_step!r} for clients="
            f"{[client.title for client, restored in zip(clients, restore_results) if not restored]}."
        )
        return False

    async def restore_selected_quest(client: Client) -> bool:
        saved = (saved_quests or {}).get(client.title)
        current = await mirror_lake_selected_quest_snapshot(client)
        logger.info(
            f"Mirror Lake selected quest after return for {client.title}: current={current}, saved={saved}, "
            "route_navigation_uses_selected_quest=False; route uses fixed zones, coordinates, and entity names."
        )
        if not saved or saved.get("quest_id") is None or saved.get("goal_id") is None:
            logger.info(
                f"Mirror Lake quest reselected=False for {client.title}: no readable saved quest IDs; "
                "route continuation is independent of quest-helper selection."
            )
            return True
        if (
            current.get("quest_id") == saved["quest_id"]
            and current.get("goal_id") == saved["goal_id"]
        ):
            logger.info(
                f"Mirror Lake quest reselected=False for {client.title}: saved quest remained selected."
            )
            return True
        try:
            registry = await client.character_registry()
            await registry.write_active_quest_id(saved["quest_id"])
            await registry.write_active_goal_id(saved["goal_id"])
            await asyncio.sleep(0.5)
            restored = await mirror_lake_selected_quest_snapshot(client)
            success = (
                restored.get("quest_id") == saved["quest_id"]
                and restored.get("goal_id") == saved["goal_id"]
            )
            logger.info(
                f"Mirror Lake quest reselected={success} for {client.title}; restored={restored}, saved={saved}."
            )
            return success
        except Exception:
            logger.exception(
                f"Mirror Lake could not restore selected quest for {client.title}; route itself remains "
                "quest-selection independent."
            )
            return True

    quest_results = await asyncio.gather(*(restore_selected_quest(client) for client in clients))
    if not all(quest_results):
        logger.warning(
            f"Mirror Lake selected quest verification was incomplete for clients="
            f"{[client.title for client, restored in zip(clients, quest_results) if not restored]}; "
            "continuing because this route does not use quest-helper navigation."
        )

    logger.info(
        f"Mirror Lake returned to active dungeon successfully; route state=RESUMING_SAVED_STEP, "
        f"saved_route_step={saved_route_step!r}, zones="
        f"{dict(zip([client.title for client in clients], await asyncio.gather(*(client.zone_name() for client in clients))))}."
    )
    return True


async def mirror_lake_selected_quest_snapshot(client: Client) -> Dict[str, Any]:
    snapshot: Dict[str, Any] = {
        "quest_id": None,
        "goal_id": None,
        "objective": None,
    }
    try:
        snapshot["quest_id"] = int(await client.quest_id())
        snapshot["goal_id"] = int(await client.goal_id())
    except Exception as error:
        snapshot["id_error"] = f"{type(error).__name__}: {error}"
    try:
        if not await client.is_loading() and await is_visible_by_path(client, quest_name_path):
            window = await get_window_from_path(client.root_window, quest_name_path)
            text = await window.maybe_text() if window else None
            if text:
                snapshot["objective"] = text.replace("<center>", "").replace("</center>", "")
    except Exception as error:
        snapshot["objective_error"] = f"{type(error).__name__}: {error}"
    return snapshot


async def recover_mirror_lake_health_wisps(
    clients: List[Client],
    threshold: float = MIRROR_LAKE_HEALTH_WISP_THRESHOLD,
    max_distance: float = MIRROR_LAKE_HEALTH_WISP_SCAN_RADIUS,
    timeout_seconds: float = MIRROR_LAKE_HEALTH_WISP_TIMEOUT_SECONDS,
    saved_route_step: str = "unknown",
):
    if not clients or not any(getattr(client, "mirror_lake_heal_between_fights", True) for client in clients):
        logger.debug("Mirror Lake between-fight healing is disabled.")
        return True

    threshold = float(getattr(clients[0], "mirror_lake_health_threshold", threshold) or threshold)
    max_distance = float(getattr(clients[0], "mirror_lake_health_scan_radius", max_distance) or max_distance)
    timeout_seconds = float(
        getattr(clients[0], "mirror_lake_health_scan_timeout_seconds", timeout_seconds) or timeout_seconds
    )
    savannah_enabled = bool(getattr(clients[0], "mirror_lake_savannah_health_fallback_enabled", True))
    savannah_timeout = float(getattr(clients[0], "mirror_lake_savannah_health_timeout_seconds", 35.0) or 35.0)
    use_potions = bool(getattr(clients[0], "mirror_lake_use_potion_fallback", True))
    potion_threshold = float(
        getattr(clients[0], "mirror_lake_potion_health_threshold", threshold) or threshold
    )
    stop_if_unhealed = bool(getattr(clients[0], "mirror_lake_stop_if_low_health_no_heal", True))
    baobab_departure_preverified = bool(
        not savannah_enabled
        or all(
            getattr(client, "mirror_lake_baobab_recall_verified_for_departure", False) is True
            for client in clients
        )
    )
    is_final_fight = "spidermodelstarburstr11" in re.sub(
        r"[^a-z0-9]", "", saved_route_step.casefold()
    )
    initial_zones = {client.title: await client.zone_name() for client in clients}
    logger.info(
        f"Mirror Lake route state=POST_COMBAT_HEAL_CHECK; saved_route_step={saved_route_step!r}, "
        f"threshold={threshold:.0%}, current_zones={initial_zones}, "
        f"potion_fallback_enabled={use_potions}, potion_threshold={potion_threshold:.0%}, "
        f"savannah_enabled={savannah_enabled}, "
        f"Baobab_recall_preverified_for_departure={baobab_departure_preverified}, "
        f"stop_if_low_health_no_heal={stop_if_unhealed}, "
        f"final_fight={is_final_fight}."
    )
    emergency_combat_lock = asyncio.Lock()

    async def health_state(client: Client) -> Tuple[int, int, float]:
        current = int(await client.stats.current_hitpoints())
        maximum = int(await client.stats.max_hitpoints())
        return current, maximum, (current / maximum if maximum > 0 else 0.0)

    async def handle_emergency_combat(location_label: str) -> bool:
        async with emergency_combat_lock:
            active = [client for client in clients if await client.in_battle()]
            if not active:
                return False
            logger.warning(
                f"Mirror Lake unintended combat detected during healing/travel at {location_label}; "
                f"active_clients={[client.title for client in active]}. Starting role-specific emergency combat."
            )

            if len(active) == 1 and len(clients) == 2:
                pulled = active[0]
                partner = next(client for client in clients if client is not pulled)
                if (
                    not await partner.in_battle()
                    and await partner.zone_name() == await pulled.zone_name()
                    and not await partner.is_loading()
                ):
                    logger.info(
                        f"Mirror Lake emergency combat join: teleporting {partner.title} to pulled client "
                        f"{pulled.title} so p2 Storm can finish the unintended fight."
                    )
                    await partner.teleport(await pulled.body.position())
                    join_deadline = asyncio.get_running_loop().time() + 7.0
                    while asyncio.get_running_loop().time() < join_deadline:
                        if await partner.in_battle():
                            break
                        await asyncio.sleep(0.25)
                    active = [client for client in clients if await client.in_battle()]

            coordinator = MirrorLakeRoundCoordinator("Savannah emergency healing combat")
            tasks = []
            for client in active:
                if client.title.casefold() == "p2":
                    provider = MirrorLakeStormEmergencyCombatProvider(coordinator=coordinator)
                    role = "Storm emergency hitter"
                else:
                    provider = MirrorLakeBalanceEmergencyCombatProvider(coordinator=coordinator)
                    role = "Balance support/damage fallback"
                logger.info(
                    f"Mirror Lake emergency combat handler assigned client={client.title}, role={role}; "
                    "every priority line ends in an explicit pass fallback."
                )
                tasks.append(SprintyCombat(client, provider, True).wait_for_combat())
            if not tasks:
                logger.error(
                    "Mirror Lake emergency combat was detected but no active client remained by handler start."
                )
                return False
            await asyncio.gather(*tasks)
            defeated_clients = []
            for client in clients:
                try:
                    if int(await client.stats.current_hitpoints()) <= 0:
                        defeated_clients.append(client.title)
                except Exception:
                    pass
            if defeated_clients:
                raise RuntimeError(
                    f"Mirror Lake emergency combat ended with defeated clients={defeated_clients}; "
                    "healing route cannot continue safely."
                )
            logger.info(
                f"Mirror Lake emergency combat completed at {location_label}; resuming bounded health route."
            )
            return True

    async def collect_until_threshold(
        client: Client,
        scan_radius: float,
        scan_timeout: float,
        location_label: str,
    ) -> bool:
        deadline = asyncio.get_running_loop().time() + scan_timeout
        visited_ids = set()
        last_candidate_count = None
        logger.info(
            f"Mirror Lake local/active wisp search started for {client.title} in {location_label}: "
            f"zone={await client.zone_name()!r}, radius={scan_radius:.0f}, timeout={scan_timeout:.1f}s, "
            f"threshold={threshold:.0%}."
        )

        async def describe_entity(entity, origin: XYZ) -> Dict[str, Any]:
            detail: Dict[str, Any] = {"id": None, "name": "<unreadable>", "distance": None}
            try:
                detail["id"] = await entity.global_id_full()
            except Exception:
                pass
            try:
                template = await entity.object_template()
                if template:
                    detail["name"] = await template.object_name()
            except Exception:
                pass
            try:
                detail["distance"] = round(calc_Distance(origin, await entity.location()), 1)
            except Exception:
                pass
            return detail

        async def nearby_entity_summary(scan_radius_value: float) -> List[Dict[str, Any]]:
            try:
                sprinter = SprintyClient(client)
                origin = await client.body.position()
                entities = await sprinter.get_base_entity_list()
                details = []
                for entity in entities:
                    detail = await describe_entity(entity, origin)
                    if detail["distance"] is not None and detail["distance"] <= scan_radius_value:
                        details.append(detail)
                    if len(details) >= 25:
                        break
                return details
            except Exception as error:
                return [{"summary_error": f"{type(error).__name__}: {error}"}]

        while asyncio.get_running_loop().time() < deadline:
            if any([await client.in_battle() for client in clients]):
                await handle_emergency_combat(location_label)
                deadline = max(deadline, asyncio.get_running_loop().time() + 1.0)
            current, maximum, ratio = await health_state(client)
            if maximum > 0 and ratio >= threshold:
                logger.info(
                    f"Mirror Lake health recovery complete for {client.title} in {location_label}: "
                    f"health={current}/{maximum} ({ratio:.1%})."
                )
                return True

            sprinter = SprintyClient(client)
            origin = await client.body.position()
            wisps = await sprinter.get_health_wisps(visited_ids)
            wisp_query = "WispHealth"
            if not wisps:
                wisps = await sprinter.get_base_entities_with_vague_name("health", visited_ids)
                wisp_query = "vague health fallback matching entitytp health"
            try:
                safe_wisps = await sprinter.find_safe_entities_from(wisps, safe_distance=1200)
            except Exception as error:
                safe_wisps = []
                logger.debug(
                    f"Mirror Lake safe-wisp filtering failed for {client.title} in {location_label}: "
                    f"{type(error).__name__}: {error}; using bounded unfiltered candidates."
                )
            candidate_pool = safe_wisps if safe_wisps else wisps
            safety_mode = "safe" if safe_wisps else "unfiltered-bounded-fallback"
            candidates = []
            for wisp in candidate_pool:
                try:
                    position = await wisp.location()
                except Exception:
                    continue
                distance = calc_Distance(origin, position)
                if distance <= scan_radius:
                    candidates.append((distance, wisp, position))
            if last_candidate_count != len(candidates):
                candidate_details = [
                    await describe_entity(candidate[1], origin)
                    for candidate in sorted(candidates, key=lambda candidate: candidate[0])[:12]
                ]
                logger.info(
                    f"Mirror Lake health wisp scan for {client.title} in {location_label}: "
                    f"raw_wisps={len(wisps)}, safe_wisps={len(safe_wisps)}, "
                    f"candidates_within_radius={len(candidates)}, radius={scan_radius:.0f}, "
                    f"query={wisp_query!r}, selection_mode={safety_mode}, candidates={candidate_details}."
                )
                last_candidate_count = len(candidates)
            if not candidates:
                await asyncio.sleep(0.4)
                continue

            distance, wisp, position = min(candidates, key=lambda candidate: candidate[0])
            try:
                visited_ids.add(await wisp.global_id_full())
            except Exception:
                pass
            logger.info(
                f"Mirror Lake health recovery for {client.title} in {location_label}: "
                f"health={current}/{maximum} ({ratio:.1%}), collecting wisp at distance={distance:.0f}, "
                f"selection_mode={safety_mode}, chosen={await describe_entity(wisp, origin)}."
            )
            await client.teleport(position)
            await asyncio.sleep(0.7)
            if any([await active_client.in_battle() for active_client in clients]):
                await handle_emergency_combat(f"{location_label} after wisp movement")
            after_current, after_maximum, after_ratio = await health_state(client)
            logger.info(
                f"Mirror Lake health after wisp attempt for {client.title} in {location_label}: "
                f"before={current}/{maximum} ({ratio:.1%}), after={after_current}/{after_maximum} "
                f"({after_ratio:.1%}), increased={after_current > current}."
            )

        current, maximum, ratio = await health_state(client)
        nearby_entities = await nearby_entity_summary(scan_radius)
        logger.info(
            f"Mirror Lake local/active wisp search ended for {client.title} in {location_label} after "
            f"{scan_timeout:.1f}s; zone={await client.zone_name()!r}, health={current}/{maximum} ({ratio:.1%}), "
            f"nearby_entities={nearby_entities}."
        )
        return maximum > 0 and ratio >= threshold

    async def low_clients(
        required_threshold: float = threshold,
        context: str = "post-fight",
    ) -> List[Client]:
        result = []
        for client in clients:
            current, maximum, ratio = await health_state(client)
            logger.info(
                f"Mirror Lake {context} health check: client={client.title}, "
                f"health={current}/{maximum} ({ratio:.1%}), threshold={required_threshold:.0%}."
            )
            if maximum <= 0 or ratio < required_threshold:
                result.append(client)
        return result

    async def savannah_health_patrol() -> Tuple[bool, bool]:
        route_deadline = asyncio.get_running_loop().time() + savannah_timeout
        starting_health = {
            client.title: await health_state(client)
            for client in clients
        }
        starting_positions = {
            client.title: await client.body.position()
            for client in clients
        }
        logger.info(
            f"Mirror Lake Savannah health route started: zone={MIRROR_LAKE_SAVANNAH_ZONE!r}, "
            f"starting_health={starting_health}, starting_positions={starting_positions}, "
            f"waypoint_count={len(MIRROR_LAKE_SAVANNAH_HEALTH_WAYPOINTS)}, "
            f"timeout={savannah_timeout:.1f}s."
        )

        route = [("arrival-area", None), *MIRROR_LAKE_SAVANNAH_HEALTH_WAYPOINTS]
        for waypoint_number, (label, waypoint) in enumerate(route, start=1):
            remaining_low = await low_clients()
            if not remaining_low:
                logger.info(
                    f"Mirror Lake Savannah health route complete before waypoint {waypoint_number}: "
                    "all_clients_healed=True, route_exhausted=False."
                )
                return True, False

            remaining_time = route_deadline - asyncio.get_running_loop().time()
            if remaining_time <= 0:
                logger.warning(
                    f"Mirror Lake Savannah health route timeout reached before waypoint {waypoint_number}; "
                    f"remaining_low={[client.title for client in remaining_low]}."
                )
                return False, True

            logger.info(
                f"Mirror Lake Savannah health route waypoint {waypoint_number}/{len(route)}: "
                f"label={label!r}, coordinate={waypoint}, low_clients="
                f"{[client.title for client in remaining_low]}, remaining_time={remaining_time:.1f}s."
            )
            if waypoint is not None:
                movement_results = {}
                for client in remaining_low:
                    try:
                        await client.teleport(waypoint)
                        movement_results[client.title] = True
                    except Exception as error:
                        movement_results[client.title] = f"{type(error).__name__}: {error}"
                await asyncio.sleep(0.8)
                if any([await active_client.in_battle() for active_client in clients]):
                    await handle_emergency_combat(f"Savannah waypoint {waypoint_number} ({label})")
                positions_after = {}
                zones_after = {}
                for client in remaining_low:
                    zones_after[client.title] = await client.zone_name()
                    try:
                        positions_after[client.title] = await client.body.position()
                    except Exception as error:
                        positions_after[client.title] = f"{type(error).__name__}: {error}"
                logger.info(
                    f"Mirror Lake Savannah waypoint movement result: waypoint={waypoint_number}, "
                    f"movement_results={movement_results}, positions_after={positions_after}, "
                    f"zones_after={zones_after}."
                )
                if any(zone != MIRROR_LAKE_SAVANNAH_ZONE for zone in zones_after.values()):
                    logger.error(
                        f"Mirror Lake Savannah patrol left the expected zone at waypoint={waypoint_number}; "
                        f"zones_after={zones_after}. Route patrol is stopping."
                    )
                    return False, True

            remaining_time = route_deadline - asyncio.get_running_loop().time()
            remaining_waypoints = len(route) - waypoint_number + 1
            scan_budget = min(4.0, max(0.5, remaining_time / max(1, remaining_waypoints)))
            logger.info(
                f"Mirror Lake Savannah entity scan at waypoint {waypoint_number}: "
                f"scan_budget={scan_budget:.1f}s, scan_radius=6000."
            )
            await asyncio.gather(*(
                collect_until_threshold(
                    client,
                    6000.0,
                    scan_budget,
                    f"Savannah waypoint {waypoint_number} ({label})",
                )
                for client in remaining_low
            ))
            health_after_waypoint = {
                client.title: await health_state(client)
                for client in clients
            }
            logger.info(
                f"Mirror Lake Savannah health after waypoint {waypoint_number}: "
                f"health={health_after_waypoint}."
            )

        remaining_low = await low_clients()
        all_healed = not remaining_low
        logger.log(
            "INFO" if all_healed else "WARNING",
            f"Mirror Lake Savannah health route exhausted: all_clients_healed={all_healed}, "
            f"route_exhausted=True, remaining_low={[client.title for client in remaining_low]}."
        )
        return all_healed, True

    local_low = await low_clients()
    if not local_low:
        logger.info(
            "Mirror Lake health already sufficient for p1/p2; skipping healing movement and "
            f"resuming saved route step={saved_route_step!r}."
        )
        return True
    try:
        await asyncio.gather(*(
            collect_until_threshold(client, max_distance, timeout_seconds, "current Mirror Lake zone")
            for client in local_low
        ))
    except Exception:
        logger.exception(
            "Mirror Lake local health-wisp scan failed; continuing to bounded outside-dungeon fallback."
        )
    remaining_low = await low_clients()

    if remaining_low:
        potion_candidates = await low_clients(
            potion_threshold,
            context="potion-fallback eligibility",
        )
        logger.info(
            f"Mirror Lake potion fallback decision: enabled={use_potions}, "
            f"candidates={[client.title for client in potion_candidates]}, "
            f"remaining_low={[client.title for client in remaining_low]}, "
            f"potion_threshold={potion_threshold:.0%}."
        )
        if use_potions and potion_candidates:
            potion_results = {}
            for client in potion_candidates:
                before_current, before_maximum, before_ratio = await health_state(client)
                try:
                    potion_count = float(await client.stats.potion_charge())
                except Exception as error:
                    potion_count = 0.0
                    potion_count_error = f"{type(error).__name__}: {error}"
                else:
                    potion_count_error = None
                attempted = potion_count >= 1.0
                failure_reason = None
                if attempted:
                    try:
                        await use_potion(client)
                    except Exception as error:
                        failure_reason = f"{type(error).__name__}: {error}"
                        logger.exception(
                            f"Mirror Lake potion fallback failed while sending potion input for {client.title}."
                        )
                else:
                    failure_reason = (
                        f"no potion charge available (count={potion_count}, error={potion_count_error})"
                    )
                health_samples = []
                after_current, after_maximum, after_ratio = (
                    before_current,
                    before_maximum,
                    before_ratio,
                )
                if attempted and failure_reason is None:
                    potion_deadline = asyncio.get_running_loop().time() + 4.0
                    while asyncio.get_running_loop().time() < potion_deadline:
                        await asyncio.sleep(0.5)
                        after_current, after_maximum, after_ratio = await health_state(client)
                        health_samples.append((after_current, after_maximum, after_ratio))
                        if after_maximum > 0 and after_ratio >= threshold:
                            break
                try:
                    potion_count_after = float(await client.stats.potion_charge())
                except Exception as error:
                    potion_count_after = None
                    potion_count_after_error = f"{type(error).__name__}: {error}"
                else:
                    potion_count_after_error = None
                max_health_changed = after_maximum != before_maximum
                succeeded = bool(
                    attempted
                    and failure_reason is None
                    and (
                        after_current > before_current
                        or (after_maximum > 0 and after_ratio >= threshold)
                    )
                )
                potion_results[client.title] = {
                    "health_before": (before_current, before_maximum, before_ratio),
                    "potion_count_before": potion_count,
                    "potion_count_after": potion_count_after,
                    "attempted": attempted,
                    "succeeded": succeeded,
                    "health_after": (after_current, after_maximum, after_ratio),
                    "health_samples": health_samples,
                    "max_health_changed": max_health_changed,
                    "failure_reason": failure_reason,
                }
                logger.log(
                    "INFO" if succeeded else "WARNING",
                    f"Mirror Lake potion fallback result: client={client.title}, "
                    f"health_before={before_current}/{before_maximum} ({before_ratio:.1%}), "
                    f"potion_attempted={attempted}, potion_succeeded={succeeded}, "
                    f"potion_count_before={potion_count}, potion_count_after={potion_count_after}, "
                    f"health_after={after_current}/{after_maximum} ({after_ratio:.1%}), "
                    f"max_health_changed={max_health_changed}, health_samples={health_samples}, "
                    f"reason={failure_reason!r}, potion_count_after_error={potion_count_after_error!r}."
                )
            logger.info(f"Mirror Lake potion fallback summary: results={potion_results}.")
            remaining_low = await low_clients()
        elif not use_potions:
            logger.warning(
                "Mirror Lake potion fallback skipped because mirror_lake_use_potion_fallback=False."
            )
        else:
            logger.warning(
                "Mirror Lake potion fallback skipped because no client was below the configured "
                f"potion threshold={potion_threshold:.0%}."
            )

    return_succeeded = True
    if remaining_low and savannah_enabled:
        if not baobab_departure_preverified:
            logger.warning(
                "Mirror Lake Baobab Recall was not preverified for this departure; the bot will defer "
                "to the authoritative inside-dungeon Recall visibility/grayed check before clicking."
            )
        left_active_dungeon = False
        healing_travel_error: Optional[Exception] = None
        original_zones = {client.title: await client.zone_name() for client in clients}
        saved_quests = {
            client.title: await mirror_lake_selected_quest_snapshot(client)
            for client in clients
        }
        logger.warning(
            f"Mirror Lake route state=LEAVING_TO_HEAL; saved_route_step={saved_route_step!r}, "
            f"original_zones={original_zones}, saved_selected_quests={saved_quests}. "
            f"Mirror Lake local healing was insufficient for {[client.title for client in remaining_low]}; "
            f"starting bounded active-wisp Savannah fallback for both clients through Baobab Crossroads. "
            f"HOME, housing, house World Gates, and passive regeneration are not used."
        )

        async def wait_for_zone_change_from(client: Client, starting_zone: str, timeout: float) -> str:
            deadline = asyncio.get_running_loop().time() + timeout
            last_zone = object()
            while asyncio.get_running_loop().time() < deadline:
                if any([await active_client.in_battle() for active_client in clients]):
                    await handle_emergency_combat("zone transition during healing/travel")
                zone = await client.zone_name()
                loading = await client.is_loading()
                if zone != last_zone:
                    logger.info(
                        f"Mirror Lake fallback zone poll for {client.title}: zone={zone!r}, "
                        f"loading={loading}, starting_zone={starting_zone!r}."
                    )
                    last_zone = zone
                if isinstance(zone, str) and zone != starting_zone and not loading:
                    return zone
                await asyncio.sleep(0.25)
            raise TimeoutError(
                f"client={client.title} did not leave zone={starting_zone!r} within {timeout:.1f}s"
            )

        async def travel_to_zafaria_hub(client: Client):
            starting_zone = await client.zone_name()
            if starting_zone == MIRROR_LAKE_HUB_ZONE:
                logger.info(
                    f"Mirror Lake Baobab Crossroads travel skipped for {client.title}: already in hub."
                )
                return
            if starting_zone not in MIRROR_LAKE_DUNGEON_ZONES:
                raise RuntimeError(
                    f"Baobab travel expected a Mirror Lake dungeon zone for {client.title}; "
                    f"current_zone={starting_zone!r}"
                )
            logger.info(
                f"Mirror Lake Baobab Crossroads travel started for {client.title}: "
                f"using the pre-set Baobab teleport mark from active dungeon zone={starting_zone!r}; "
                "HOME and END are not used, and the Return to Dungeon instance is preserved."
            )
            for attempt in range(1, 3):
                recall_window = await get_window_from_path(client.root_window, teleport_mark_recall_path)
                recall_visible = bool(recall_window and await recall_window.is_visible())
                recall_grayed = bool(recall_window and await recall_window.is_control_grayed())
                recall_timer_window = await get_window_from_path(
                    client.root_window,
                    teleport_mark_recall_timer_path,
                )
                recall_timer_text = ""
                if recall_timer_window:
                    recall_timer_text = (await recall_timer_window.maybe_text() or "").replace(
                        "<center>", ""
                    ).replace("</center>", "").strip()
                logger.info(
                    f"Mirror Lake Baobab Crossroads travel for {client.title}: "
                    f"Recall attempt={attempt}/2, recall_button_visible={recall_visible}, "
                    f"recall_button_grayed={recall_grayed}, recall_timer={recall_timer_text!r}, "
                    f"zone_before={starting_zone!r}."
                )
                if not recall_visible:
                    await asyncio.sleep(0.5)
                    continue
                if recall_grayed:
                    client.mirror_lake_baobab_recall_verified_for_departure = False
                    logger.error(
                        f"Mirror Lake Recall click skipped for {client.title}: button is disabled/grayed, "
                        f"timer={recall_timer_text!r}. The bot will not retry the same inert control."
                    )
                    if is_final_fight:
                        break
                    raise RuntimeError(
                        "Cannot leave active Mirror Lake dungeon to heal because Baobab Recall is disabled "
                        "and no safe fallback route exists. Set and preserve the Baobab mark before the run."
                    )
                logger.info(
                    f"Mirror Lake Recall click attempted for {client.title}; zone_before={starting_zone!r}."
                )
                await click_window_by_path(client, teleport_mark_recall_path)
                try:
                    zone = await wait_for_zone_change_from(client, starting_zone, 8.0)
                except TimeoutError:
                    logger.warning(
                        f"Mirror Lake Baobab Crossroads travel attempt={attempt}/2 timed out for "
                        f"{client.title}; zone_after={await client.zone_name()!r}, "
                        "zone_change_detected=False."
                    )
                    continue
                logger.info(
                    f"Mirror Lake Recall result for {client.title}: zone_before={starting_zone!r}, "
                    f"zone_after={zone!r}, zone_change_detected={zone != starting_zone}."
                )
                if zone == MIRROR_LAKE_HUB_ZONE:
                    client.mirror_lake_baobab_recall_verified_for_departure = True
                    return_visible = await is_visible_by_path(client, dungeon_recall_path)
                    logger.info(
                        f"Mirror Lake Baobab Crossroads travel succeeded for {client.title}; zone={zone!r}, "
                        f"Return_to_Dungeon_visible={return_visible}, "
                        "Baobab_recall_verified_for_departure=True."
                    )
                    return
                raise RuntimeError(
                    f"Baobab teleport-mark Recall sent {client.title} to unexpected zone={zone!r}; "
                    f"expected={MIRROR_LAKE_HUB_ZONE!r}"
                )

            if is_final_fight:
                logger.warning(
                    f"Mirror Lake Recall failed for {client.title} after the final fight; using the known "
                    f"completed-dungeon exit at {MIRROR_LAKE_FINAL_EXIT} as a bounded fallback."
                )
                await client.teleport(MIRROR_LAKE_FINAL_EXIT)
                zone = await wait_for_zone_change_from(client, starting_zone, 15.0)
                if zone == MIRROR_LAKE_HUB_ZONE:
                    logger.info(
                        f"Mirror Lake final-exit fallback succeeded for {client.title}; zone={zone!r}."
                    )
                    return
                raise RuntimeError(
                    f"Mirror Lake final-exit fallback sent {client.title} to unexpected zone={zone!r}."
                )

            return_button_visible = await is_visible_by_path(client, dungeon_recall_path)
            logger.error(
                f"Mirror Lake Baobab mark failed for {client.title} before the final fight; "
                f"current_zone={await client.zone_name()!r}, Return_to_Dungeon_visible={return_button_visible}. "
                "The bottom-right button returns to an instance and cannot safely leave an active dungeon, "
                "so the bot will stop rather than lose or corrupt the saved route. Reset the Baobab mark "
                "before starting the next run."
            )
            raise TimeoutError(
                f"Baobab Crossroads teleport-mark Recall failed for {client.title}; "
                f"current_zone={await client.zone_name()!r}. The route cannot safely leave this active "
                "dungeon step without a working Baobab mark."
            )

        try:
            travel_results = await asyncio.gather(
                *(travel_to_zafaria_hub(client) for client in clients),
                return_exceptions=True,
            )
            travel_errors = {
                client.title: f"{type(result).__name__}: {result}"
                for client, result in zip(clients, travel_results)
                if isinstance(result, BaseException)
            }
            if travel_errors:
                raise RuntimeError(f"Mirror Lake hub travel failed: {travel_errors}")
            left_active_dungeon = True
            refreshed_mark_accepted = await verify_mirror_lake_baobab_marks(
                clients,
                attempt_set=True,
                context=f"post-heal refresh after {saved_route_step}",
                require_recall_usable=False,
            )
            logger.log(
                "INFO" if refreshed_mark_accepted else "WARNING",
                f"Mirror Lake post-heal Baobab mark refresh disposition: accepted="
                f"{refreshed_mark_accepted}, fatal=False, reason="
                "Recall grayed state in Baobab hub is expected/ambiguous and will be rechecked "
                "inside the dungeon only if another external healing departure is required."
            )
            logger.info(
                f"Mirror Lake Savannah travel from Baobab Crossroads started: all clients reached the hub; "
                f"using the known "
                f"physical gate at {MIRROR_LAKE_SAVANNAH_TRANSITION} to reach active health-wisp "
                f"zone={MIRROR_LAKE_SAVANNAH_ZONE!r}."
            )
            await asyncio.gather(*(
                client.teleport(MIRROR_LAKE_SAVANNAH_TRANSITION)
                for client in clients
            ))
            await asyncio.gather(*(
                wait_for_zone_change_from(client, MIRROR_LAKE_HUB_ZONE, 20.0)
                for client in clients
            ))
            current_zones = await asyncio.gather(*(client.zone_name() for client in clients))
            if any(zone != MIRROR_LAKE_SAVANNAH_ZONE for zone in current_zones):
                raise RuntimeError(f"Savannah physical-gate travel failed; zones={current_zones}")

            logger.info(
                f"Mirror Lake Savannah travel from Baobab Crossroads succeeded; actual_zones={current_zones}. "
                "Starting bounded active health-wisp collection."
            )
            logger.info(
                f"Mirror Lake route state=HEALING_OUTSIDE_DUNGEON; saved_route_step={saved_route_step!r}."
            )
            all_healed, route_exhausted = await savannah_health_patrol()
            logger.log(
                "INFO" if all_healed else "WARNING",
                f"Mirror Lake Savannah patrol result: all_clients_healed={all_healed}, "
                f"route_exhausted={route_exhausted}."
            )
            if is_final_fight:
                logger.info(
                    "Mirror Lake final-fight healing complete; recalling from Savannah to the refreshed "
                    "Baobab mark instead of returning to the completed dungeon."
                )

                async def return_final_client_to_hub(client: Client):
                    starting_zone = await client.zone_name()
                    if starting_zone == MIRROR_LAKE_HUB_ZONE:
                        return
                    recall_visible = await is_visible_by_path(client, teleport_mark_recall_path)
                    if not recall_visible:
                        raise RuntimeError(
                            f"final Savannah-to-Baobab Recall is not visible for {client.title}"
                        )
                    await click_window_by_path(client, teleport_mark_recall_path)
                    zone = await wait_for_zone_change_from(client, starting_zone, 12.0)
                    if zone != MIRROR_LAKE_HUB_ZONE:
                        raise RuntimeError(
                            f"final Savannah-to-Baobab Recall reached {zone!r} for {client.title}"
                        )

                await asyncio.gather(*(return_final_client_to_hub(client) for client in clients))
        except Exception as error:
            healing_travel_error = error
            logger.exception("Mirror Lake Savannah health fallback failed before dungeon return.")
        finally:
            health_after = {
                client.title: await health_state(client)
                for client in clients
            }
            zones_after = {
                client.title: await client.zone_name()
                for client in clients
            }
            logger.info(
                f"Mirror Lake healing attempt finished; health_after={health_after}, "
                f"zones_after_healing={zones_after}, saved_route_step={saved_route_step!r}."
            )
            below_threshold_before_return = [
                title for title, (_, maximum, ratio) in health_after.items()
                if maximum <= 0 or ratio < threshold
            ]
            logger.log(
                "WARNING" if below_threshold_before_return else "INFO",
                f"Mirror Lake post-healing route disposition has health below threshold="
                f"{bool(below_threshold_before_return)}; low_clients={below_threshold_before_return}, "
                f"stop_if_low_health_no_heal={stop_if_unhealed}, reason="
                f"{'continuing below threshold by configuration' if below_threshold_before_return and not stop_if_unhealed else 'all clients healed or stop-after-return policy enabled'}."
            )
            if healing_travel_error is not None and not left_active_dungeon:
                return_succeeded = False
                logger.error(
                    "Cannot leave active Mirror Lake dungeon to heal because Baobab Recall is disabled "
                    "or failed and no safe fallback route exists. The bot is stopping immediately; "
                    "Return to Dungeon/resume will not run because the clients never completed departure. "
                    f"error={type(healing_travel_error).__name__}: {healing_travel_error}, "
                    f"zones={zones_after}, low_clients={below_threshold_before_return}."
                )
            elif is_final_fight:
                return_succeeded = all(
                    zone == MIRROR_LAKE_HUB_ZONE for zone in zones_after.values()
                )
                logger.log(
                    "INFO" if return_succeeded else "ERROR",
                    f"Mirror Lake final-fight route disposition: return_to_completed_dungeon=False, "
                    f"hub_ready={return_succeeded}, zones={zones_after}, saved_route_step={saved_route_step!r}."
                )
            else:
                return_succeeded = await mirror_lake_return_to_active_dungeon(
                    clients,
                    original_zones,
                    saved_route_step,
                    saved_quests,
                    emergency_combat_handler=handle_emergency_combat,
                )

        remaining_low = await low_clients()

    if not return_succeeded:
        logger.error(
            f"Mirror Lake route state=FINISHED_OR_FAILED; return/resume failed for saved_route_step="
            f"{saved_route_step!r}. Route continuation is blocked to prevent a fresh sigil loop."
        )
        return False

    if remaining_low:
        message = (
            f"Mirror Lake health recovery ended with low clients={[client.title for client in remaining_low]}; "
            f"stop_if_low_health_no_heal={stop_if_unhealed}."
        )
        if stop_if_unhealed:
            logger.error(message)
            raise RuntimeError(message)
        logger.warning(message + " Continuing route by configuration.")
        return True

    refresh_states = {
        client.title: {
            "recall_verified_for_departure": getattr(
                client,
                "mirror_lake_baobab_recall_verified_for_departure",
                None,
            ),
            "mark_refresh_attempted": getattr(
                client,
                "mirror_lake_baobab_mark_refresh_attempted",
                False,
            ),
            "mark_refresh_succeeded": getattr(
                client,
                "mirror_lake_baobab_mark_refresh_succeeded",
                False,
            ),
            "mark_refresh_uncertain": getattr(
                client,
                "mirror_lake_baobab_mark_refresh_uncertain",
                False,
            ),
        }
        for client in clients
    }
    logger.info(
        f"Mirror Lake final recovery decision=continue; saved_route_step={saved_route_step!r}, "
        f"health_above_threshold=True, return_to_dungeon_succeeded={return_succeeded}, "
        f"mark_states={refresh_states}, reason=health and dungeon route restoration are valid; "
        "any uncertain hub-side Recall state is deferred until a future departure is actually needed."
    )
    return True


class MirrorLakeCombatProvider(BaseCombatBackend):
    def __init__(
        self,
        cast_time: float = 0.2,
        coordinator: Optional[MirrorLakeRoundCoordinator] = None,
    ):
        super().__init__(cast_time)
        self.coordinator = coordinator or MirrorLakeRoundCoordinator()
        self._planned_actions: Dict[Tuple[str, int, Optional[int], Optional[int]], int] = {}

    async def get_real_round(self, r: int) -> Optional[PriorityLine]:
        return None

    async def _safe_call(self, callback, default):
        try:
            return await callback()
        except Exception:
            return default

    def _normalize_name(self, value: str) -> str:
        return re.sub(r"[^a-z0-9]", "", value.casefold())

    async def _cards(self, castable: bool) -> List[Dict[str, Any]]:
        callback = self.combat.get_castable_cards if castable else self.combat.get_cards
        cards = await self._safe_call(callback, [])
        result = []
        for card in cards:
            name = await self._safe_call(card.name, "")
            template_id = await self._safe_call(card.template_id, None)
            side_board = False
            try:
                graphical_spell = await card.get_graphical_spell()
                side_board = bool(await graphical_spell.side_board())
            except Exception:
                pass
            result.append({
                "card": card,
                "name": name,
                "normalized": self._normalize_name(name),
                "template_id": template_id,
                "side_board": side_board,
                "enchanted": bool(await self._safe_call(card.is_enchanted, False)),
            })
        return result

    def _first_card(
        self,
        cards: List[Dict[str, Any]],
        aliases: set[str],
        allow_contains: bool = False,
        side_board: Optional[bool] = None,
    ) -> Optional[Dict[str, Any]]:
        normalized_aliases = {self._normalize_name(alias) for alias in aliases}
        for card in cards:
            if side_board is not None and card["side_board"] != side_board:
                continue
            normalized = card["normalized"]
            if normalized in normalized_aliases:
                return card
            if allow_contains and any(alias in normalized for alias in normalized_aliases):
                return card
        return None

    def _matching_cards(
        self,
        cards: List[Dict[str, Any]],
        aliases: set[str],
        allow_contains: bool = False,
        side_board: Optional[bool] = None,
    ) -> List[Dict[str, Any]]:
        normalized_aliases = {self._normalize_name(alias) for alias in aliases}
        matches = []
        seen_sources = set()
        for card in cards:
            if side_board is not None and card["side_board"] != side_board:
                continue
            normalized = card["normalized"]
            if normalized not in normalized_aliases and not (
                allow_contains and any(alias in normalized for alias in normalized_aliases)
            ):
                continue
            source_key = card.get("template_id") or (card["normalized"], card["side_board"])
            if source_key in seen_sources:
                continue
            seen_sources.add(source_key)
            matches.append(card)
        return matches

    async def _member_owner_id(self, member: CombatMember, fallback: int) -> int:
        return int(await self._safe_call(member.owner_id, fallback))

    async def _hanging_effects(self, member: CombatMember):
        try:
            participant = await member.get_participant()
            return list(await participant.hanging_effects())
        except Exception:
            return None

    async def _active_effects(self, member: CombatMember):
        try:
            participant = await member.get_participant()
            return list(await participant.hanging_effects()) + list(await participant.aura_effects())
        except Exception:
            return None

    async def _duplicate_effect(
        self,
        label: str,
        target: CombatMember,
        target_owner_id: int,
        base_card: Dict[str, Any],
        enchant_card: Optional[Dict[str, Any]],
        round_number: int,
    ) -> Tuple[bool, str]:
        base_template_id = base_card.get("template_id")
        enchant_template_id = enchant_card.get("template_id") if enchant_card else 0
        action_key = (label, target_owner_id, base_template_id, enchant_template_id)
        planned_round = self._planned_actions.get(action_key)
        effects = await self._active_effects(target)

        if effects is not None and base_template_id is not None:
            for effect in effects:
                effect_base_id = await self._safe_call(effect.spell_template_id, None)
                effect_enchant_id = await self._safe_call(effect.enchantment_spell_template_id, 0)
                if effect_base_id == base_template_id and int(effect_enchant_id or 0) == int(enchant_template_id or 0):
                    return True, (
                        f"matching effect source detected base={base_template_id}, "
                        f"enchant={enchant_template_id}"
                    )

            if planned_round is not None and round_number - planned_round <= 1:
                return True, f"selected in round {planned_round}; waiting for state update"
            return False, "exact base/enchantment source is not active"

        if planned_round is not None:
            return True, "effect source is unreadable; using safe per-combat fallback memory"

        logger.debug(
            f"Mirror Lake duplicate detection uncertain for {label}: "
            f"base_template_id={base_template_id}, enchant_template_id={enchant_template_id}, "
            f"effects_readable={effects is not None}."
        )
        return False, "source detection unavailable before first selection"

    def _remember_action(
        self,
        label: str,
        target_owner_id: int,
        base_card: Dict[str, Any],
        enchant_card: Optional[Dict[str, Any]],
        round_number: int,
    ):
        self._planned_actions[(
            label,
            target_owner_id,
            base_card.get("template_id"),
            enchant_card.get("template_id") if enchant_card else 0,
        )] = round_number

    def _named_action(
        self,
        base_card: Dict[str, Any],
        target_type: TargetType,
        target_index: Optional[int] = None,
        enchant_card: Optional[Dict[str, Any]] = None,
    ) -> MoveConfig:
        enchant = NamedSpell(enchant_card["name"], True) if enchant_card else None
        return MoveConfig(
            Move(NamedSpell(base_card["name"], True), enchant),
            TargetData(target_type, target_index),
        )

    def _enchant_action(self, enchant_card: Dict[str, Any], target_card: Dict[str, Any]) -> MoveConfig:
        return MoveConfig(
            Move(NamedSpell(enchant_card["name"], True)),
            TargetData(TargetType.type_spell, NamedSpell(target_card["name"], True)),
        )

    def _pass(self) -> MoveConfig:
        return MoveConfig(Move(NamedSpell("pass", True)))

    def _priority(self, action: Optional[MoveConfig]) -> PriorityLine:
        return PriorityLine([action, self._pass()] if action is not None else [self._pass()])

    def _priority_actions(self, actions: List[MoveConfig]) -> PriorityLine:
        return PriorityLine([*actions, self._pass()])

    def _standalone_discard(self, card: Dict[str, Any]) -> MoveConfig:
        return MoveConfig(
            Move(NamedSpell("discard", True)),
            TargetData(TargetType.type_spell, NamedSpell(card["name"], True)),
        )

    async def _enemy_state(self) -> List[Dict[str, Any]]:
        enemies = await self._safe_call(self.combat.get_enemies, [])
        result = []
        for index, enemy in enumerate(enemies):
            school_id = None
            template_id = None
            try:
                participant = await enemy.get_participant()
                school_id = await participant.primary_magic_school_id()
                template_id = await participant.template_id_full()
            except Exception:
                pass
            result.append({
                "index": index,
                "member": enemy,
                "owner_id": await self._member_owner_id(enemy, index),
                "template_id": template_id,
                "name": await self._safe_call(enemy.name, "<unreadable>"),
                "health": int(await self._safe_call(enemy.health, 0)),
                "max_health": int(await self._safe_call(enemy.max_health, 0)),
                "is_boss": bool(await self._safe_call(enemy.is_boss, False)),
                "school_id": school_id,
                "school": school_to_str.get(school_id, f"Unknown({school_id})"),
            })
        return result

    async def _enchant_pierce_bonus(self, enchant_card: Dict[str, Any]) -> Tuple[int, str]:
        try:
            effects = await enchant_card["card"].get_spell_effects()
            for effect in effects:
                effect_type = await effect.effect_type()
                if effect_type in {
                    SpellEffects.modify_card_armor_piercing,
                    SpellEffects.modify_outgoing_armor_piercing,
                }:
                    bonus = int(await effect.effect_param())
                    return bonus, f"read from {effect_type.name} effect"
        except Exception as error:
            logger.debug(
                f"Mirror Lake could not read {enchant_card['name']} pierce effect: "
                f"{type(error).__name__}: {error}."
            )
        return UNSTOPPABLE_FALLBACK_PIERCE, "API effect unreadable; using conservative Unstoppable 10% fallback"

    async def _card_base_damage(self, card: Dict[str, Any], fallback: int) -> int:
        try:
            effects = await card["card"].get_spell_effects()
            damage_values = []
            for effect in effects:
                if await effect.effect_type() in {SpellEffects.damage, SpellEffects.damage_no_crit}:
                    damage_values.append(int(await effect.effect_param()))
            if damage_values:
                damage = max(damage_values)
                logger.debug(
                    f"Mirror Lake read base damage={damage} from {card['name']!r} card effects; "
                    f"side_board={card['side_board']}."
                )
                return damage
        except Exception as error:
            logger.debug(
                f"Mirror Lake could not read base damage for {card['name']!r}: "
                f"{type(error).__name__}: {error}."
            )
        logger.debug(
            f"Mirror Lake using fallback base damage={fallback} for {card['name']!r}; "
            f"side_board={card['side_board']}."
        )
        return fallback

    async def _support_action_effects(
        self,
        label: str,
        base_card: Dict[str, Any],
        enchant_card: Optional[Dict[str, Any]],
        target_owner_id: int,
    ) -> Dict[str, Any]:
        plan = {
            "label": label,
            "target_owner_id": target_owner_id,
            "outgoing_damage_percent": 0,
            "pierce_percent": 0,
            "incoming_damage_percent": 0,
            "effect_source": "unreadable",
        }
        try:
            effects = await base_card["card"].get_spell_effects()
            for effect in effects:
                effect_type = await effect.effect_type()
                effect_param = int(await effect.effect_param())
                if effect_type == SpellEffects.modify_outgoing_damage:
                    plan["outgoing_damage_percent"] = effect_param
                elif effect_type == SpellEffects.modify_outgoing_armor_piercing:
                    plan["pierce_percent"] = effect_param
                elif effect_type == SpellEffects.modify_incoming_damage:
                    plan["incoming_damage_percent"] = effect_param

            if enchant_card is not None:
                enchant_effects = await enchant_card["card"].get_spell_effects()
                for effect in enchant_effects:
                    effect_type = await effect.effect_type()
                    effect_param = int(await effect.effect_param())
                    if effect_type == SpellEffects.modify_card_charm:
                        plan["outgoing_damage_percent"] += effect_param
                    elif effect_type == SpellEffects.modify_card_ward:
                        plan["incoming_damage_percent"] += effect_param
            plan["effect_source"] = "card effect API"
        except Exception as error:
            if self._normalize_name(label) == "dragonspear":
                plan["pierce_percent"] = 20
                plan["effect_source"] = "known Dragonspear 20% fallback"
            logger.debug(
                f"Mirror Lake same-round support effect read failed for {label}: "
                f"{type(error).__name__}: {error}; plan={plan}."
            )
        return plan

    def _elephant_cheat_state(self, enemies: List[Dict[str, Any]]) -> Dict[str, Any]:
        elephant = next(
            (
                enemy for enemy in enemies
                if "elephantspectralguardian" in self._normalize_name(enemy["name"])
            ),
            None,
        )
        guardians = [
            enemy for enemy in enemies
            if enemy is not elephant and "spectralguardian" in self._normalize_name(enemy["name"])
        ]
        detected = bool(
            self.coordinator.is_elephant_guardian_fight
            or elephant is not None
        )
        return {
            "detected": detected,
            "detection_reason": (
                f"route entity {self.coordinator.fight_entity_name!r}"
                if self.coordinator.is_elephant_guardian_fight
                else "Elephant Spectral Guardian enemy name"
                if elephant is not None
                else "not detected"
            ),
            "elephant": elephant,
            "guardians": guardians,
            "guardians_alive": bool(guardians),
        }

    def _readable_enemies(self, enemies: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        return [{key: value for key, value in enemy.items() if key != "member"} for enemy in enemies]

    async def _has_major_setup(self, member: CombatMember, effect_types, disposition: HangingDisposition) -> bool:
        effects = await self._hanging_effects(member)
        if effects is None:
            return False
        for effect in effects:
            effect_type = await self._safe_call(effect.effect_type, None)
            effect_disposition = await self._safe_call(effect.disposition, None)
            effect_param = await self._safe_call(effect.effect_param, 0)
            if effect_type in effect_types and effect_disposition in {disposition, HangingDisposition.both} and effect_param > 0:
                return True
        return False

    async def _major_storm_shields(self, enemy: Dict[str, Any]) -> List[Dict[str, Any]]:
        effects = await self._hanging_effects(enemy["member"])
        if effects is None:
            logger.debug(
                f"Mirror Lake shield inspection unavailable for enemy({enemy['index']}) {enemy['name']!r}."
            )
            return []

        readable_effects = []
        major_shields = []
        for effect in effects:
            effect_type = await self._safe_call(effect.effect_type, None)
            disposition = await self._safe_call(effect.disposition, None)
            effect_param = int(await self._safe_call(effect.effect_param, 0) or 0)
            damage_type = await self._safe_call(effect.damage_type, None)
            template_id = await self._safe_call(effect.spell_template_id, None)
            detail = {
                "effect_type": getattr(effect_type, "name", str(effect_type)),
                "disposition": getattr(disposition, "name", str(disposition)),
                "effect_param": effect_param,
                "damage_type": damage_type,
                "template_id": template_id,
            }
            readable_effects.append(detail)
            if (
                effect_type == SpellEffects.modify_incoming_damage
                and effect_param <= -80
                and damage_type in {STORM_SCHOOL_ID, UNIVERSAL_SCHOOL_ID}
            ):
                major_shields.append(detail)

        logger.debug(
            f"Mirror Lake enemy ward inspection: enemy({enemy['index']}) {enemy['name']!r}, "
            f"effects={readable_effects}, major_storm_shields={major_shields}."
        )
        return major_shields


class MirrorLakeBalanceSupportCombatProvider(MirrorLakeCombatProvider):
    def __init__(
        self,
        cast_time: float = 0.2,
        coordinator: Optional[MirrorLakeRoundCoordinator] = None,
    ):
        super().__init__(cast_time, coordinator)
        self._fight_priority_feint_selected = False

    async def get_relative_round(self, r: int) -> Optional[PriorityLine]:
        try:
            return await self._build_priority(r)
        except Exception:
            logger.exception("Mirror Lake Balance support decision failed; passing safely.")
            return self._priority(None)

    async def _build_priority(self, round_number: int) -> PriorityLine:
        allies = await self._safe_call(self.combat.get_allies, [])
        enemies = await self._enemy_state()
        castable = await self._cards(castable=True)
        hand = await self._cards(castable=False)
        logger.debug(
            f"Mirror Lake Balance hand={[card['name'] for card in hand]}, "
            f"castables={[card['name'] for card in castable]}, "
            f"allies={len(allies)}, enemies={self._readable_enemies(enemies)}."
        )

        if len(allies) != 1:
            logger.debug(
                f"Mirror Lake Balance passing: expected exactly one ally (p2 Storm), found {len(allies)}; "
                f"refusing to guess an ally target."
            )
            return self._priority(None)

        hitter = allies[0]
        hitter_index = 0
        hitter_owner_id = await self._member_owner_id(hitter, 0)
        living = [enemy for enemy in enemies if enemy["health"] > 0]
        bosses = [enemy for enemy in living if enemy["is_boss"]]
        cheat_state = self._elephant_cheat_state(living)
        best_boss = max(bosses, key=lambda enemy: enemy["health"], default=None)
        tse_tse_targets = [
            enemy for enemy in living
            if "tsetse" in self._normalize_name(enemy["name"])
        ] or bosses
        first_fight_boss = max(
            tse_tse_targets,
            key=lambda enemy: (
                "tsetse" in self._normalize_name(enemy["name"]),
                enemy["health"],
                -enemy["index"],
            ),
            default=None,
        )
        elephant_target = cheat_state["elephant"] or max(
            living,
            key=lambda enemy: (
                "elephant" in self._normalize_name(enemy["name"]),
                enemy["health"],
                -enemy["index"],
            ),
            default=None,
        )
        turn_number = round_number + 1
        logger.debug(
            f"Mirror Lake Balance target selection: hitter=ally({hitter_index}) owner={hitter_owner_id}, "
            f"boss_detected={best_boss is not None}, boss_target={best_boss['index'] if best_boss else None}, "
            f"cheat_fight={cheat_state['detected']}, cheat_reason={cheat_state['detection_reason']}, "
            f"guardians_alive={[enemy['name'] for enemy in cheat_state['guardians']]}, "
            f"relative_round={round_number}, turn_number={turn_number}, "
            f"fight1={self.coordinator.is_tse_tse_fight}."
        )

        sharpen = self._first_card(castable, {"Sharpened Blade", "Sharpened"})
        potent = self._first_card(castable, {"Potent Trap", "Potent"})
        dragonspear = self._first_card(castable, {"Dragonspear", "Dragon Spear"}, allow_contains=True)
        elemental = self._first_card(
            castable,
            {"Elemental Blade", "Tri Blade", "TriBlade"},
            allow_contains=True,
        )
        feint = self._first_card(castable, {"Feint"}, allow_contains=True)
        balanceblades = self._matching_cards(castable, {"Balanceblade", "Balance Blade"}, allow_contains=True)
        reshuffle_in_hand = self._first_card(hand, {"Reshuffle"}, allow_contains=True)
        reshuffle = self._first_card(castable, {"Reshuffle"}, allow_contains=True)

        candidates = []
        special_feint_target = None
        special_feint_reason = None
        if self.coordinator.is_tse_tse_fight and not self._fight_priority_feint_selected:
            special_feint_target = first_fight_boss
            special_feint_reason = "first-fight main-boss Feint priority"
        elif (
            cheat_state["detected"]
            and turn_number >= 2
            and not self._fight_priority_feint_selected
        ):
            special_feint_target = elephant_target
            special_feint_reason = "second-fight shielded-Elephant Feint priority from turn 2 onward"

        if special_feint_reason:
            logger.info(
                f"Mirror Lake Balance fight-specific Feint check: reason={special_feint_reason}, "
                f"turn={turn_number}, target="
                f"{special_feint_target['name'] if special_feint_target else None!r}, "
                f"Feint_castable={feint is not None}, Potent_castable={potent is not None}, "
                f"already_selected={self._fight_priority_feint_selected}."
            )
            if special_feint_target and potent and feint:
                candidates.append((
                    "Potent Feint",
                    feint,
                    potent,
                    special_feint_target["member"],
                    special_feint_target["owner_id"],
                    TargetType.type_enemy,
                    special_feint_target["index"],
                ))
            if special_feint_target and feint:
                candidates.append((
                    "Feint",
                    feint,
                    None,
                    special_feint_target["member"],
                    special_feint_target["owner_id"],
                    TargetType.type_enemy,
                    special_feint_target["index"],
                ))
        elif cheat_state["detected"] and turn_number == 1:
            logger.info(
                "Mirror Lake Balance second-fight Feint saved on turn 1; it becomes top priority on turn 2."
            )

        if cheat_state["detected"] and dragonspear:
            candidates.append(("Dragonspear", dragonspear, None, hitter, hitter_owner_id, TargetType.type_ally, hitter_index))

        if sharpen and elemental:
            candidates.append(("Sharpened Elemental Blade", elemental, sharpen, hitter, hitter_owner_id, TargetType.type_ally, hitter_index))

        if sharpen:
            for balanceblade in balanceblades:
                candidates.append(("Sharpened Balanceblade", balanceblade, sharpen, hitter, hitter_owner_id, TargetType.type_ally, hitter_index))

        if elemental:
            candidates.append(("Elemental Blade", elemental, None, hitter, hitter_owner_id, TargetType.type_ally, hitter_index))

        for balanceblade in balanceblades:
            candidates.append(("Balanceblade", balanceblade, None, hitter, hitter_owner_id, TargetType.type_ally, hitter_index))

        storm_needs_setup = self.coordinator.storm_still_needs_setup(round_number)
        allow_normal_feint = not (
            self.coordinator.is_tse_tse_fight or cheat_state["detected"]
        ) and not self._fight_priority_feint_selected
        if allow_normal_feint and best_boss and storm_needs_setup and potent and feint:
            candidates.append(("Potent Feint", feint, potent, best_boss["member"], best_boss["owner_id"], TargetType.type_enemy, best_boss["index"]))

        if allow_normal_feint and best_boss and storm_needs_setup and feint:
            candidates.append(("Feint", feint, None, best_boss["member"], best_boss["owner_id"], TargetType.type_enemy, best_boss["index"]))
        elif feint and not best_boss:
            logger.debug("Mirror Lake Balance skipped Feint: no living boss exists; Feint is boss-only.")
        elif feint and not storm_needs_setup:
            logger.debug("Mirror Lake Balance saved Feint: Storm already has an all-enemy lethal hit plan.")

        for label, base, enchant, target, target_owner_id, target_type, target_index in candidates:
            duplicate, reason = await self._duplicate_effect(
                label, target, target_owner_id, base, enchant, round_number
            )
            if duplicate:
                logger.debug(f"Mirror Lake Balance skipped {label}: {reason}.")
                continue
            self._remember_action(label, target_owner_id, base, enchant, round_number)
            if special_feint_target is not None and label in {"Feint", "Potent Feint"}:
                self._fight_priority_feint_selected = True
            support_plan = await self._support_action_effects(
                label,
                base,
                enchant,
                target_owner_id,
            )
            self.coordinator.publish_balance_action(round_number, support_plan)
            logger.info(
                f"Mirror Lake Balance selected {label}; target={target_type.name}({target_index}), "
                f"boss_only={label in {'Feint', 'Potent Feint'}}, stack_reason={reason}, "
                f"fight_specific_reason={special_feint_reason if special_feint_target is not None else None}, "
                f"same_round_storm_plan={support_plan}."
            )
            return self._priority(self._named_action(base, target_type, target_index, enchant))

        fight_continuing = bool(living)
        reshuffle_useful = bool(fight_continuing and storm_needs_setup)
        logger.info(
            f"Mirror Lake Balance support fallback state: hand={[card['name'] for card in hand]}, "
            f"castables={[card['name'] for card in castable]}, support_actions_available=False, "
            f"Reshuffle_in_hand={reshuffle_in_hand is not None}, "
            f"Reshuffle_castable={reshuffle is not None}, fight_continuing={fight_continuing}, "
            f"Storm_still_needs_support={storm_needs_setup}, Reshuffle_useful={reshuffle_useful}."
        )
        if reshuffle and reshuffle_useful:
            logger.info(
                "Mirror Lake Balance selected Reshuffle; target=type_self, reason=no useful "
                "non-duplicate support action remains and the fight still needs Storm setup/support."
            )
            return self._priority(self._named_action(reshuffle, TargetType.type_self))

        reshuffle_skip_reason = (
            "not in hand/castable"
            if reshuffle is None
            else "Storm already has a lethal plan or no living enemy remains"
        )
        logger.debug(
            "Mirror Lake Balance passing only because no valid non-duplicate Tri/Elemental Blade, "
            "Balanceblade, cheat-fight Dragonspear, or later boss-only Feint action is castable, "
            f"and Reshuffle was skipped because {reshuffle_skip_reason}. Clash is intentionally "
            "excluded because it cannot solve the Elephant cheat shield."
        )
        return self._priority(None)


class MirrorLakeBalanceEmergencyCombatProvider(MirrorLakeBalanceSupportCombatProvider):
    async def _build_priority(self, round_number: int) -> PriorityLine:
        allies = await self._safe_call(self.combat.get_allies, [])
        if allies:
            return await super()._build_priority(round_number)

        castable = await self._cards(castable=True)
        logger.info(
            f"Mirror Lake emergency Balance action selection: round={round_number}, allies=0, "
            f"castables={[card['name'] for card in castable]}; trying any AoE damage, then any damage, "
            "then explicit pass."
        )
        return self._priority_actions([
            MoveConfig(
                Move(TemplateSpell([SpellType.type_damage, SpellType.type_aoe])),
                TargetData(TargetType.type_aoe),
            ),
            MoveConfig(
                Move(TemplateSpell([SpellType.type_damage])),
                TargetData(TargetType.type_enemy, 0),
            ),
        ])


class MirrorLakeStormEmergencyCombatProvider(MirrorLakeCombatProvider):
    async def get_relative_round(self, r: int) -> Optional[PriorityLine]:
        try:
            return await self._build_priority(r)
        except Exception:
            logger.exception("Mirror Lake emergency Storm decision failed; passing safely.")
            return self._priority(None)

    async def _build_priority(self, round_number: int) -> PriorityLine:
        castable = await self._cards(castable=True)
        tempest = self._first_card(castable, {"Tempest"}, allow_contains=True, side_board=False)
        storm_lord = self._first_card(castable, {"Storm Lord"}, allow_contains=True)
        sharpen = self._first_card(castable, {"Sharpened Blade", "Sharpened"})
        stormblade = self._first_card(castable, {"Stormblade", "Storm Blade"}, allow_contains=True)
        galvanic = self._first_card(castable, {"Galvanic Field"}, allow_contains=True)
        logger.info(
            f"Mirror Lake emergency Storm action selection: round={round_number}, "
            f"castables={[card['name'] for card in castable]}."
        )
        if tempest is not None:
            logger.info("Mirror Lake emergency Storm selected Tempest immediately to end the random fight.")
            return self._priority(self._named_action(tempest, TargetType.type_enemies))
        if storm_lord is not None:
            logger.info("Mirror Lake emergency Storm selected Storm Lord to end the random fight.")
            return self._priority(self._named_action(storm_lord, TargetType.type_enemies))
        if stormblade is not None:
            label = "Sharpened Stormblade" if sharpen is not None else "Stormblade"
            logger.info(f"Mirror Lake emergency Storm selected {label}; no preferred AoE is castable.")
            return self._priority(
                self._named_action(
                    stormblade,
                    TargetType.type_self,
                    enchant_card=sharpen,
                )
            )
        if galvanic is not None:
            logger.info("Mirror Lake emergency Storm selected Galvanic Field; no preferred AoE/blade is castable.")
            return self._priority(self._named_action(galvanic, TargetType.type_self))
        logger.info(
            "Mirror Lake emergency Storm passing intentionally: Tempest, Storm Lord, Stormblade, and "
            "Galvanic Field are not castable."
        )
        return self._priority(None)


class MirrorLakeStormHitterCombatProvider(MirrorLakeCombatProvider):
    def __init__(
        self,
        cast_time: float = 0.2,
        coordinator: Optional[MirrorLakeRoundCoordinator] = None,
    ):
        super().__init__(cast_time, coordinator)
        self._planned_hit_enchants: Dict[int, Dict[str, Any]] = {}
        self._last_mass_prism_round: Optional[int] = None
        self._elephant_hit_selected = False

    async def _storm_pip_state(self, caster: CombatMember) -> Dict[str, Any]:
        normal_pips = int(await self._safe_call(caster.normal_pips, 0))
        power_pips = int(await self._safe_call(caster.power_pips, 0))
        school_pips = {
            "balance": 0,
            "death": 0,
            "fire": 0,
            "ice": 0,
            "life": 0,
            "myth": 0,
            "storm": 0,
        }
        pip_source = "CombatMember normal/power pips only"
        try:
            participant = await caster.get_participant()
            pip_count = await participant.pip_count() if participant is not None else None
            if pip_count is not None:
                for school in school_pips:
                    callback = getattr(pip_count, f"{school}_pips")
                    school_pips[school] = int(await callback())
                pip_source = "CombatParticipant DynamicPipCount including archmastery school pips"
        except Exception as error:
            logger.warning(
                f"Mirror Lake Storm school-pip read failed; using normal/power fallback: "
                f"{type(error).__name__}: {error}."
            )

        school_pip_total = sum(school_pips.values())
        effective_storm_pips = normal_pips + (power_pips * 2) + (school_pip_total * 2)
        return {
            "normal_pips": normal_pips,
            "power_pips": power_pips,
            "school_pips": school_pips,
            "school_pip_total": school_pip_total,
            "raw_visible_pips": normal_pips + power_pips + school_pip_total,
            "effective_storm_pips": effective_storm_pips,
            "source": pip_source,
        }

    async def get_relative_round(self, r: int) -> Optional[PriorityLine]:
        try:
            return await self._build_priority(r)
        except Exception:
            logger.exception("Mirror Lake Storm hitter decision failed; passing safely.")
            return self._priority(None)

    async def _build_priority(self, round_number: int) -> PriorityLine:
        caster = await self._safe_call(self.combat.get_client_member, None)
        enemies = await self._enemy_state()
        living = [enemy for enemy in enemies if enemy["health"] > 0]
        castable = await self._cards(castable=True)
        hand = await self._cards(castable=False)
        pip_state = {
            "normal_pips": 0,
            "power_pips": 0,
            "school_pips": {},
            "school_pip_total": 0,
            "raw_visible_pips": 0,
            "effective_storm_pips": 0,
            "source": "caster unavailable",
        }
        if caster is not None:
            pip_state = await self._storm_pip_state(caster)
        effective_pips = pip_state["effective_storm_pips"]

        logger.debug(
            f"Mirror Lake Storm hand={[card['name'] for card in hand]}, "
            f"castables={[card['name'] for card in castable]}, pip_state={pip_state}, "
            f"enemies={self._readable_enemies(enemies)}."
        )

        if caster is None or not living:
            logger.debug("Mirror Lake Storm passing: caster or living enemy state is unavailable.")
            return self._priority(None)

        sharpen = self._first_card(castable, {"Sharpened Blade", "Sharpened"})
        stormblades = self._matching_cards(castable, {"Stormblade", "Storm Blade"}, allow_contains=True)
        galvanic_field = self._first_card(castable, {"Galvanic Field"}, allow_contains=True)
        galvanic_in_hand = self._first_card(hand, {"Galvanic Field"}, allow_contains=True)
        mass_storm_prism = self._first_card(castable, {"Mass Storm Prism"})
        storm_prism = self._first_card(castable, {"Storm Prism"})
        prism_cards_in_hand = [
            card for card in hand
            if card["normalized"] in {"massstormprism", "stormprism"}
        ]
        epic = self._first_card(castable, {"Epic"})
        unstoppable = self._first_card(castable, {"Unstoppable"}, allow_contains=True)
        unstoppable_in_hand = self._first_card(hand, {"Unstoppable"}, allow_contains=True)
        tempest = self._first_card(castable, {"Tempest"}, allow_contains=True, side_board=False)
        storm_lord = self._first_card(castable, {"Storm Lord"}, allow_contains=True, side_board=False)
        storm_lord_tc = self._first_card(castable, {"Storm Lord"}, allow_contains=True, side_board=True)
        reshuffle = self._first_card(castable, {"Reshuffle"}, allow_contains=True)
        cheat_state = self._elephant_cheat_state(living)
        first_elephant_hit = bool(cheat_state["detected"] and not self._elephant_hit_selected)
        preferred_enchant = None
        if cheat_state["detected"] and unstoppable is not None:
            pierce_bonus, pierce_reason = await self._enchant_pierce_bonus(unstoppable)
            preferred_enchant = {
                "card": unstoppable,
                "label": "Unstoppable",
                "damage_bonus": 0,
                "pierce_bonus": pierce_bonus,
                "reason": pierce_reason,
            }
        elif epic is not None:
            preferred_enchant = {
                "card": epic,
                "label": "Epic",
                "damage_bonus": EPIC_DAMAGE_BONUS,
                "pierce_bonus": 0,
                "reason": (
                    "Unstoppable unavailable in Elephant cheat fight; falling back to Epic damage math"
                    if cheat_state["detected"]
                    else "normal Mirror Lake damage enchant"
                ),
            }

        logger.info(
            f"Mirror Lake fight-state: route_entity={self.coordinator.fight_entity_name!r}, "
            f"cheat_fight={cheat_state['detected']}, detection_reason={cheat_state['detection_reason']}, "
            f"elephant={self._readable_enemies([cheat_state['elephant']]) if cheat_state['elephant'] else None}, "
            f"guardians_alive={self._readable_enemies(cheat_state['guardians'])}, "
            f"preferred_enchant={preferred_enchant['label'] if preferred_enchant else None}, "
            f"enchant_reason={preferred_enchant['reason'] if preferred_enchant else 'no legal enchant available'}."
        )
        logger.info(
            f"Mirror Lake Elephant first-hit enchant state: second_fight_detected={cheat_state['detected']}, "
            f"first_storm_hit={first_elephant_hit}, unstoppable_in_hand={unstoppable_in_hand is not None}, "
            f"unstoppable_castable={unstoppable is not None}, "
            f"guardians_alive={[enemy['name'] for enemy in cheat_state['guardians']]}."
        )
        logger.info(
            f"Mirror Lake Storm Galvanic Field state: in_hand={galvanic_in_hand is not None}, "
            f"castable={galvanic_field is not None}, round={round_number}."
        )

        def enchant_for(hit_card: Dict[str, Any]) -> Optional[Dict[str, Any]]:
            if not hit_card["enchanted"]:
                return preferred_enchant
            planned = self._planned_hit_enchants.get(hit_card.get("template_id"))
            if planned is not None:
                return {**planned, "card": None}
            if cheat_state["detected"]:
                return {
                    "card": None,
                    "label": "Existing enchant (type unreadable)",
                    "damage_bonus": 0,
                    "pierce_bonus": 0,
                    "reason": "conservative cheat-fight estimate for an already-enchanted card",
                }
            return {
                "card": None,
                "label": "Existing damage enchant",
                "damage_bonus": EPIC_DAMAGE_BONUS,
                "pierce_bonus": 0,
                "reason": "normal profile assumes its existing enchant is Epic",
            }

        hits = []
        if tempest:
            tempest_enchant = enchant_for(tempest)
            tempest_damage = TEMPEST_DAMAGE_PER_PIP * effective_pips
            if tempest_enchant:
                tempest_damage += tempest_enchant["damage_bonus"]
            logger.info(
                f"Mirror Lake Tempest damage inputs: normal_pips={pip_state['normal_pips']}, "
                f"power_pips={pip_state['power_pips']}, school_pips={pip_state['school_pips']}, "
                f"raw_visible_pips={pip_state['raw_visible_pips']}, "
                f"effective_storm_pips={effective_pips}, damage_per_pip={TEMPEST_DAMAGE_PER_PIP}, "
                f"enchant={tempest_enchant['label'] if tempest_enchant else None}, "
                f"enchant_damage={tempest_enchant['damage_bonus'] if tempest_enchant else 0}, "
                f"base_damage={tempest_damage}, pip_source={pip_state['source']}."
            )
            hits.append({
                "label": "Tempest",
                "card": tempest,
                "card_was_enchanted": tempest["enchanted"],
                "enchant": tempest_enchant["card"] if tempest_enchant else None,
                "enchant_label": tempest_enchant["label"] if tempest_enchant else None,
                "base_damage": tempest_damage,
                "pierce_bonus": tempest_enchant["pierce_bonus"] if tempest_enchant else 0,
            })
        if storm_lord:
            storm_lord_enchant = enchant_for(storm_lord)
            storm_lord_damage = await self._card_base_damage(storm_lord, STORM_LORD_DAMAGE)
            if storm_lord_enchant:
                storm_lord_damage += storm_lord_enchant["damage_bonus"]
            hits.append({
                "label": "Storm Lord",
                "card": storm_lord,
                "card_was_enchanted": storm_lord["enchanted"],
                "enchant": storm_lord_enchant["card"] if storm_lord_enchant else None,
                "enchant_label": storm_lord_enchant["label"] if storm_lord_enchant else None,
                "base_damage": storm_lord_damage,
                "pierce_bonus": storm_lord_enchant["pierce_bonus"] if storm_lord_enchant else 0,
            })
        if storm_lord_tc:
            storm_lord_tc_damage = await self._card_base_damage(storm_lord_tc, STORM_LORD_DAMAGE)
            hits.append({
                "label": "Storm Lord TC",
                "card": storm_lord_tc,
                "card_was_enchanted": storm_lord_tc["enchanted"],
                "enchant": None,
                "enchant_label": None,
                "base_damage": storm_lord_tc_damage,
                "pierce_bonus": 0,
            })

        for enemy in living:
            enemy["prism_present"] = await self._enemy_has_storm_prism(enemy["member"])
            enemy["prism_needed"] = enemy["school_id"] == STORM_SCHOOL_ID and not enemy["prism_present"]
            enemy["major_storm_shields"] = await self._major_storm_shields(enemy)
        elephant_shield_observed = bool(
            cheat_state["elephant"]
            and cheat_state["elephant"].get("major_storm_shields")
        )
        elephant_shield_phase_active = bool(
            elephant_shield_observed
            or (cheat_state["detected"] and cheat_state["guardians_alive"])
        )
        logger.info(
            f"Mirror Lake Elephant shield phase: detected={cheat_state['detected']}, "
            f"guardians_alive={cheat_state['guardians_alive']}, "
            f"elephant_major_shield_observed={elephant_shield_observed}, "
            f"shield_phase_active={elephant_shield_phase_active}, "
            f"phase_basis={'ward memory' if elephant_shield_observed else 'known fight route and living guardian roster'}."
        )
        for hit in hits:
            hit["unstoppable_legal"] = bool(
                first_elephant_hit
                and unstoppable is not None
                and not hit["card_was_enchanted"]
                and hit["enchant_label"] == "Unstoppable"
            )
        logger.info(
            f"Mirror Lake Elephant hit/enchant candidates: first_storm_hit={first_elephant_hit}, "
            f"shield_active={elephant_shield_phase_active}, candidates="
            f"{[{'hit': hit['label'], 'card_was_enchanted': hit['card_was_enchanted'], 'selected_enchant': hit['enchant_label'], 'unstoppable_legal': hit['unstoppable_legal'], 'unstoppable_pierce_bonus': hit['pierce_bonus']} for hit in hits]}."
        )

        storm_enemies_needing_prism = [enemy for enemy in living if enemy["prism_needed"]]
        storm_enemies_with_prism = [enemy for enemy in living if enemy["school_id"] == STORM_SCHOOL_ID and enemy["prism_present"]]
        prism_target = max(
            storm_enemies_needing_prism,
            key=lambda enemy: (enemy["is_boss"], enemy["health"], -enemy["index"]),
            default=None,
        )
        mass_prism_pending = bool(
            self._last_mass_prism_round is not None
            and round_number - self._last_mass_prism_round <= 1
        )
        logger.info(
            f"Mirror Lake Storm prism-state: fight_number={self.coordinator.fight_number}, "
            f"legacy_goliath_route_flag={self.coordinator.is_all_storm_goliath_fight}, "
            f"storm_enemies={[enemy['name'] for enemy in living if enemy['school_id'] == STORM_SCHOOL_ID]}, "
            f"already_prismed={[enemy['name'] for enemy in storm_enemies_with_prism]}, "
            f"missing_prism={[enemy['name'] for enemy in storm_enemies_needing_prism]}, "
            f"mass_prism_castable={mass_storm_prism is not None}, single_prism_castable={storm_prism is not None}, "
            f"mass_prism_pending={mass_prism_pending}, "
            f"prism_cards_in_hand={[card['name'] for card in prism_cards_in_hand]}. "
            "Observed enemy schools override route-name assumptions."
        )

        accepted_hit = None
        accepted_hits = []
        balance_action = self.coordinator.current_balance_action(round_number)
        logger.info(
            f"Mirror Lake same-round coordination: round={round_number}, p1_enters_first=True, "
            f"balance_action={balance_action}. Only API-readable support values are included in lethal math."
        )
        for hit in hits:
            rows, kills_all = await self._kill_check_rows(
                caster,
                hit,
                living,
                effective_pips,
                balance_action,
                pip_state,
            )
            if cheat_state["detected"] and hit["enchant_label"] == "Unstoppable":
                comparison_hit = {
                    **hit,
                    "enchant": None,
                    "enchant_label": None,
                    "pierce_bonus": 0,
                    "unstoppable_legal": False,
                }
                comparison_rows, _ = await self._kill_check_rows(
                    caster,
                    comparison_hit,
                    living,
                    effective_pips,
                    balance_action,
                    pip_state,
                )
                logger.info(
                    f"Mirror Lake Unstoppable damage comparison for {hit['label']}: "
                    f"pierce_bonus={hit['pierce_bonus']}, with_unstoppable="
                    f"{[(row['enemy'], row['estimated_damage']) for row in rows]}, without_unstoppable="
                    f"{[(row['enemy'], row['estimated_damage']) for row in comparison_rows]}."
                )
            guardian_rows = [row for row in rows if not row["is_elephant"]]
            kills_guardians = bool(guardian_rows) and all(row["would_kill"] for row in guardian_rows)
            guardian_first_exception = bool(
                cheat_state["detected"]
                and cheat_state["guardians_alive"]
                and elephant_shield_phase_active
                and kills_guardians
            )
            for row in rows:
                logger.info(f"Mirror Lake Storm kill-check: {row}")
            logger.debug(
                f"Mirror Lake Storm kill-check result: spell={hit['label']}, "
                f"enchant={hit['enchant_label']}, kills_all={kills_all}, "
                f"kills_all_non_elephant_guardians={kills_guardians}, "
                f"guardian_first_exception={guardian_first_exception}."
            )
            if not kills_all and not guardian_first_exception:
                logger.info(
                    f"Mirror Lake Storm rejected {hit['label']}[{hit['enchant_label']}]: surviving intended "
                    f"targets={[row['enemy'] for row in rows if not row['would_kill']]}. Continuing setup."
                )
            else:
                logger.info(
                    f"Mirror Lake Storm will skip additional blade/setup actions because "
                    f"{hit['label']}[{hit['enchant_label']}] is already lethal for mode="
                    f"{'kill-all' if kills_all else 'kill-guardians-first'}."
                )
            if accepted_hit is None and (kills_all or guardian_first_exception):
                accepted_hit = {
                    **hit,
                    "acceptance_mode": "kill-all" if kills_all else "kill-guardians-first",
                }
            if kills_all or guardian_first_exception:
                accepted_hits.append({
                    **hit,
                    "acceptance_mode": "kill-all" if kills_all else "kill-guardians-first",
                })

        self.coordinator.publish_storm_plan(round_number, can_kill=accepted_hit is not None)

        caster_owner_id = await self._member_owner_id(caster, -1)

        force_mass_prism = bool(
            accepted_hit is None
            and storm_enemies_needing_prism
            and mass_storm_prism is not None
            and not mass_prism_pending
            and len(storm_enemies_needing_prism) > 1
        )
        if force_mass_prism:
            self._last_mass_prism_round = round_number
            logger.info(
                f"Mirror Lake Storm selected Mass Storm Prism for {len(storm_enemies_needing_prism)} "
                "observed unprismed Storm enemies; route flags did not force this action."
            )
            return self._priority(
                self._named_action(mass_storm_prism, TargetType.type_enemies)
            )

        if accepted_hit is not None and storm_enemies_needing_prism:
            logger.info(
                f"Mirror Lake Storm skipped additional prism setup because {accepted_hit['label']} already "
                f"passes the intended-target lethal check through current Storm resist/wards."
            )

        if (
            accepted_hit is None
            and prism_target is not None
            and storm_prism is not None
            and not mass_prism_pending
        ):
            duplicate, reason = await self._duplicate_effect(
                "Storm Prism",
                prism_target["member"],
                prism_target["owner_id"],
                storm_prism,
                None,
                round_number,
            )
            if not duplicate:
                self._remember_action(
                    "Storm Prism",
                    prism_target["owner_id"],
                    storm_prism,
                    None,
                    round_number,
                )
                logger.info(
                    f"Mirror Lake Storm selected Storm Prism on enemy({prism_target['index']}) "
                    f"name={prism_target['name']!r}, school={prism_target['school']}, "
                    f"boss={prism_target['is_boss']}; reason={reason}."
                )
                return self._priority(
                    self._named_action(storm_prism, TargetType.type_enemy, prism_target["index"])
                )
            logger.debug(f"Mirror Lake Storm skipped duplicate Storm Prism: {reason}.")
        elif prism_target is not None and mass_prism_pending:
            logger.info(
                "Mirror Lake Storm kept prism cards but skipped another prism cast because Mass Storm Prism "
                f"was selected in round {self._last_mass_prism_round}; waiting for combat state to update."
            )

        if (
            accepted_hit is None
            and prism_target is not None
            and mass_storm_prism is not None
            and storm_prism is None
            and not mass_prism_pending
        ):
            self._last_mass_prism_round = round_number
            logger.info(
                f"Mirror Lake Storm selected Mass Storm Prism as fallback because single Storm Prism is "
                f"unavailable or unsuitable; target={prism_target['name']!r}."
            )
            return self._priority(self._named_action(mass_storm_prism, TargetType.type_enemies))

        if accepted_hit is not None:
            missing_prism_note = ""
            if storm_enemies_needing_prism:
                missing_prism_note = (
                    "; Storm Prism is unavailable, but detailed critical damage math proves "
                    "the hit kills the Storm target despite its current resist/wards"
                )
            logger.info(
                f"Mirror Lake Storm accepted spell={accepted_hit['label']}, "
                f"enchant={accepted_hit['enchant_label']}, mode={accepted_hit['acceptance_mode']}."
            )
            if cheat_state["detected"] and first_elephant_hit:
                if accepted_hit["enchant_label"] == "Unstoppable":
                    unstoppable_reason = (
                        f"used: card was in hand/castable/legal; pierce_bonus={accepted_hit['pierce_bonus']}"
                    )
                elif unstoppable_in_hand is None:
                    unstoppable_reason = "skipped: Unstoppable was not in hand"
                elif unstoppable is None:
                    unstoppable_reason = "skipped: Unstoppable was in hand but not castable"
                elif accepted_hit["card_was_enchanted"]:
                    unstoppable_reason = "skipped: selected lethal hit was already enchanted"
                else:
                    unstoppable_reason = "skipped: Unstoppable was not legal for the selected hit"
                logger.info(
                    f"Mirror Lake Elephant first-hit Unstoppable decision: first_storm_hit=True, "
                    f"selected_hit={accepted_hit['label']}, selected_enchant={accepted_hit['enchant_label']}, "
                    f"unstoppable_in_hand={unstoppable_in_hand is not None}, "
                    f"unstoppable_castable={unstoppable is not None}, "
                    f"unstoppable_legal={accepted_hit['unstoppable_legal']}, reason={unstoppable_reason}."
                )
            if accepted_hit["acceptance_mode"] == "kill-guardians-first":
                logger.info(
                    f"Mirror Lake Elephant cheat exception active: {accepted_hit['label']} is allowed because "
                    f"it kills every non-Elephant guardian. The shielded Elephant may survive and will be "
                    f"reevaluated under normal kill-all logic after the other guardians die{missing_prism_note}."
                )
            else:
                logger.info(
                    f"Mirror Lake Storm kill-all acceptance: every living enemy is projected to die"
                    f"{missing_prism_note}."
                )
            lethal_actions = [
                self._named_action(
                    hit["card"],
                    TargetType.type_enemies,
                    enchant_card=hit["enchant"],
                )
                for hit in accepted_hits
            ]
            if cheat_state["detected"]:
                self._elephant_hit_selected = True
            logger.info(
                f"Mirror Lake Storm lethal action guard: preferred={accepted_hit['label']}, "
                f"ordered_fallbacks={[hit['label'] for hit in accepted_hits]}, "
                f"final_backend_actions={lethal_actions!r}, actions_valid="
                f"{all(isinstance(action, MoveConfig) for action in lethal_actions)}. "
                "Tempest is always first when lethal; pass remains only the final executor fallback."
            )
            return self._priority_actions(lethal_actions)

        prism_needed_for_plan = bool(storm_enemies_needing_prism)
        mass_prism_needed_for_plan = len(storm_enemies_needing_prism) > 1
        discard_prisms = bool(
            self.coordinator.fight_number in {2, 3}
            and prism_cards_in_hand
            and not prism_needed_for_plan
        )
        logger.info(
            f"Mirror Lake Storm prism discard plan: fight_number={self.coordinator.fight_number}, "
            f"candidates={[card['name'] for card in prism_cards_in_hand]}, "
            f"prism_needed={prism_needed_for_plan}, mass_prism_needed={mass_prism_needed_for_plan}, "
            f"discard={discard_prisms}, reason="
            f"{'fight 2/3 has no observed unprismed Storm target and no lethal prism dependency' if discard_prisms else 'keeping cards because conversion is needed, a lethal hit is taking priority, or this is outside fights 2/3'}."
        )

        if storm_enemies_needing_prism:
            logger.debug(
                f"Mirror Lake Storm has unprismed Storm enemies at indices="
                f"{[enemy['index'] for enemy in storm_enemies_needing_prism]}; Prism card castable="
                f"{storm_prism is not None}. A hit remains legal only if detailed damage still kills all enemies."
            )

        blade_candidates = []
        if sharpen:
            for stormblade in stormblades:
                blade_candidates.append(("Sharpened Stormblade", stormblade, sharpen))
        for stormblade in stormblades:
            blade_candidates.append(("Stormblade", stormblade, None))

        for label, base, enchant in blade_candidates:
            duplicate, reason = await self._duplicate_effect(
                label, caster, caster_owner_id, base, enchant, round_number
            )
            if duplicate:
                logger.debug(f"Mirror Lake Storm skipped {label}: {reason}.")
                continue
            self._remember_action(label, caster_owner_id, base, enchant, round_number)
            logger.info(
                f"Mirror Lake Storm selected {label} on self; stack_reason={reason}, "
                f"prism_discard_deferred={discard_prisms}. Useful casts always take priority over discard."
            )
            return self._priority(self._named_action(base, TargetType.type_self, enchant_card=enchant))

        if galvanic_field is not None:
            duplicate, reason = await self._duplicate_effect(
                "Galvanic Field",
                caster,
                caster_owner_id,
                galvanic_field,
                None,
                round_number,
            )
            if not duplicate:
                self._remember_action(
                    "Galvanic Field",
                    caster_owner_id,
                    galvanic_field,
                    None,
                    round_number,
                )
                logger.info(
                    f"Mirror Lake Storm selected Galvanic Field because no current AoE is lethal and "
                    f"no higher-priority Prism/Stormblade action remains; active_effect_reason={reason}."
                )
                return self._priority(self._named_action(galvanic_field, TargetType.type_self))
            logger.info(f"Mirror Lake Storm skipped Galvanic Field: {reason}.")
        elif galvanic_in_hand is not None:
            logger.info(
                "Mirror Lake Storm skipped Galvanic Field because it is in hand but is not currently castable."
            )

        if preferred_enchant is not None:
            future_card = self._first_card(hand, {"Tempest"}, allow_contains=True, side_board=False)
            future_label = "Tempest"
            if future_card is None or future_card["enchanted"]:
                future_card = self._first_card(hand, {"Storm Lord"}, allow_contains=True, side_board=False)
                future_label = "Storm Lord"
            if future_card is not None and not future_card["enchanted"]:
                template_id = future_card.get("template_id")
                planned = self._planned_hit_enchants.get(template_id)
                planned_round = planned["round_number"] if planned else None
                if planned_round is None or round_number - planned_round > 1:
                    self._planned_hit_enchants[template_id] = {
                        **preferred_enchant,
                        "card": None,
                        "round_number": round_number,
                    }
                    logger.info(
                        f"Mirror Lake Storm selected {preferred_enchant['label']} setup on future "
                        f"{future_label}; pierce_bonus={preferred_enchant['pierce_bonus']}, "
                        f"damage_bonus={preferred_enchant['damage_bonus']}, reason={preferred_enchant['reason']}."
                    )
                    return self._priority(
                        self._enchant_action(preferred_enchant["card"], future_card)
                    )
                logger.debug(
                    f"Mirror Lake Storm skipped repeated {preferred_enchant['label']} setup on {future_label}; "
                    f"selected in round {planned_round}."
                )

        damage_in_hand = any(
            self._first_card(hand, {name}, allow_contains=True) is not None
            for name in ("Tempest", "Storm Lord")
        )
        if reshuffle and not damage_in_hand and round_number >= 4:
            logger.info("Mirror Lake Storm selected Reshuffle: fight continues and no preferred attacks remain in hand.")
            return self._priority(self._named_action(reshuffle, TargetType.type_self))

        if discard_prisms:
            discard_card = prism_cards_in_hand[0]
            discard_action = self._standalone_discard(discard_card)
            logger.info(
                f"Mirror Lake Storm selected standalone discard for card={discard_card['name']!r}; "
                "no lethal hit or useful castable setup remains. Compound discard+cast actions are disabled. "
                f"validated_action={discard_action!r}."
            )
            return self._priority(discard_action)

        logger.info(
            "Mirror Lake Storm passing intentionally: no lethal hit, no required Prism/Mass Prism, "
            "no useful non-duplicate Stormblade or Galvanic Field, no legal Unstoppable/Epic setup, "
            f"no useful Reshuffle, and no valid fight-specific discard; hand={[card['name'] for card in hand]}, "
            f"castables={[card['name'] for card in castable]}, no_castable_card={not bool(castable)}."
        )
        return self._priority(None)

    async def _enemy_has_storm_prism(self, enemy: CombatMember) -> bool:
        effects = await self._hanging_effects(enemy)
        if effects is None:
            logger.debug("Mirror Lake Storm Prism detection unavailable; treating Storm enemy as unprismed.")
            return False
        for effect in effects:
            effect_type = await self._safe_call(effect.effect_type, None)
            if effect_type != SpellEffects.modify_incoming_damage_type:
                continue
            disposition = await self._safe_call(effect.disposition, None)
            if disposition not in {HangingDisposition.harmful, HangingDisposition.both}:
                continue
            damage_type = await self._safe_call(effect.damage_type, None)
            effect_param = await self._safe_call(effect.effect_param, None)
            if damage_type == STORM_SCHOOL_ID and effect_param == MYTH_SCHOOL_ID:
                return True
        return False

    async def _kill_check_rows(
        self,
        caster: CombatMember,
        hit: Dict[str, Any],
        enemies: List[Dict[str, Any]],
        effective_pips: int,
        balance_action: Optional[Dict[str, Any]] = None,
        pip_state: Optional[Dict[str, Any]] = None,
    ) -> Tuple[List[Dict[str, Any]], bool]:
        rows = []
        kills_all = bool(enemies)
        caster_owner_id = await self._member_owner_id(caster, -1)
        for enemy in enemies:
            planned_outgoing = 0
            planned_pierce = 0
            planned_incoming = 0
            if balance_action is not None:
                if balance_action["target_owner_id"] == caster_owner_id:
                    planned_outgoing = balance_action["outgoing_damage_percent"]
                    planned_pierce = balance_action["pierce_percent"]
                if balance_action["target_owner_id"] == enemy["owner_id"]:
                    planned_incoming = balance_action["incoming_damage_percent"]
            estimated_damage, estimate_reason, damage_details = await self._estimate_damage(
                caster,
                enemy["member"],
                hit["base_damage"],
                hit["pierce_bonus"] + planned_pierce,
                planned_outgoing,
                planned_incoming,
            )
            school_uncertain = enemy["school_id"] is None
            major_shields = enemy.get("major_storm_shields", [])
            would_kill = bool(
                estimated_damage is not None
                and estimated_damage >= enemy["health"]
                and not school_uncertain
            )
            if not would_kill:
                kills_all = False
            total_pierce_before_wards = float(
                damage_details.get("caster_total_pierce_before_effects") or 0
            )
            shield_pierce_details = [
                {
                    "shield_before_pierce": shield.get("effect_param"),
                    "pierce_available": total_pierce_before_wards,
                    "shield_after_pierce": min(
                        0,
                        float(shield.get("effect_param") or 0) + total_pierce_before_wards,
                    ),
                }
                for shield in major_shields
            ]
            rows.append({
                "spell": hit["label"],
                "enchant": hit["enchant_label"],
                "enchant_pierce_bonus": hit["pierce_bonus"],
                "effective_pips": effective_pips,
                "normal_pips": (pip_state or {}).get("normal_pips"),
                "power_pips": (pip_state or {}).get("power_pips"),
                "school_pips": (pip_state or {}).get("school_pips"),
                "school_pip_total": (pip_state or {}).get("school_pip_total"),
                "raw_visible_pips": (pip_state or {}).get("raw_visible_pips"),
                "pip_source": (pip_state or {}).get("source"),
                "base_damage": hit["base_damage"],
                "same_round_balance_action": balance_action,
                "critical_applied": damage_details.get("critical_applied"),
                "critical_multiplier": damage_details.get("critical_multiplier"),
                "caster_damage_stat": damage_details.get("caster_damage_stat"),
                "caster_base_pierce": damage_details.get("caster_base_pierce"),
                "remaining_pierce_after_wards": damage_details.get("remaining_pierce_after_wards"),
                "blade_sources": [
                    effect for effect in damage_details.get("caster_effects", [])
                    if effect["effect_type"] in {"modify_outgoing_damage", "modify_outgoing_damage_flat"}
                ],
                "pierce_sources": [
                    effect for effect in damage_details.get("caster_effects", [])
                    if effect["effect_type"] == "modify_outgoing_armor_piercing"
                ],
                "trap_sources": [
                    effect for effect in damage_details.get("target_effects", [])
                    if effect["effect_type"] == "modify_incoming_damage" and effect["effect_param"] > 0
                ],
                "shield_sources": [
                    effect for effect in damage_details.get("target_effects", [])
                    if effect["effect_type"] == "modify_incoming_damage" and effect["effect_param"] < 0
                ],
                "prism_sources": [
                    effect for effect in damage_details.get("target_effects", [])
                    if effect["effect_type"] == "modify_incoming_damage_type"
                ],
                "original_damage_school": school_to_str.get(
                    damage_details.get("initial_damage_type", STORM_SCHOOL_ID),
                    f"Unknown({damage_details.get('initial_damage_type', STORM_SCHOOL_ID)})",
                ),
                "converted_damage_school": school_to_str.get(
                    damage_details.get("final_damage_type", STORM_SCHOOL_ID),
                    f"Unknown({damage_details.get('final_damage_type', STORM_SCHOOL_ID)})",
                ),
                "damage_school_converted": damage_details.get("damage_type_converted", False),
                "enemy_resist_or_boost_stat_used": damage_details.get("target_final_resist_stat"),
                "enemy_resist_or_boost_multiplier_used": damage_details.get("final_target_resist_multiplier"),
                "enemy": enemy["name"],
                "enemy_id": enemy["owner_id"],
                "enemy_index": enemy["index"],
                "school": enemy["school"],
                "school_id": enemy["school_id"],
                "health": enemy["health"],
                "boss": enemy["is_boss"],
                "prism_present": enemy["prism_present"],
                "prism_needed": enemy["prism_needed"],
                "major_storm_shield": bool(major_shields),
                "major_storm_shields": major_shields,
                "shield_pierce_details": shield_pierce_details,
                "estimated_damage": estimated_damage,
                "would_kill": would_kill,
                "school_uncertain": school_uncertain,
                "is_elephant": "elephantspectralguardian" in self._normalize_name(enemy["name"]),
                "reason": (
                    "enemy school unreadable; conservative hit rejection"
                    if school_uncertain
                    else "Elephant cheat shield remains active; Clash/wand removal is intentionally disabled"
                    if major_shields and not would_kill
                    else "kills despite missing Storm Prism under detailed current-state math"
                    if enemy["prism_needed"] and would_kill
                    else "unprismed Storm target survives; Prism/setup required"
                    if enemy["prism_needed"]
                    else estimate_reason
                ),
            })
        return rows, kills_all

    async def _estimate_damage(
        self,
        caster: CombatMember,
        enemy: CombatMember,
        base_damage: int,
        bonus_armor_piercing: int = 0,
        bonus_outgoing_damage_percent: int = 0,
        bonus_incoming_damage_percent: int = 0,
    ) -> Tuple[Optional[int], str, Dict[str, Any]]:
        diagnostics: Dict[str, Any] = {}
        try:
            client = self.combat.client
            members = await self.combat.get_members()
            caster_id = await caster.owner_id()
            target_id = await enemy.owner_id()
            global_effect = None
            combat_resolver = await client.duel.combat_resolver()
            if combat_resolver is not None:
                global_effect = await combat_resolver.global_effect()
            damage = await base_damage_calculation_from_id(
                client,
                members,
                caster_id,
                target_id,
                base_damage,
                STORM_SCHOOL_ID,
                global_effect,
                force_crit=True,
                bonus_armor_piercing=bonus_armor_piercing,
                bonus_outgoing_damage_percent=bonus_outgoing_damage_percent,
                bonus_incoming_damage_percent=bonus_incoming_damage_percent,
                diagnostics=diagnostics,
            )
            return max(0, int(damage)), (
                f"detailed combat math; Storm critical forced/assumed; "
                f"combined bonus pierce={bonus_armor_piercing}%; "
                f"planned outgoing={bonus_outgoing_damage_percent}%; "
                f"planned incoming={bonus_incoming_damage_percent}%"
            ), diagnostics
        except Exception as error:
            logger.debug(f"Mirror Lake Storm damage estimate unavailable: {error}")
            return None, f"damage estimate unavailable: {type(error).__name__}", diagnostics
