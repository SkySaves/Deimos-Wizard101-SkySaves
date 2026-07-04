import asyncio
from typing import Dict, Iterable, List, Optional

from loguru import logger
from wizwalker import Client, Keycode, XYZ
from wizwalker.extensions.wizsprinter.sprinty_combat import SprintyCombat

from src.sprinty_client import SprintyClient
from src.teleport_math import navmap_tp
from src.paths import advance_dialog_path, dialog_window_path
from src.utils import click_window_by_path, is_visible_by_path
from src.waterworks_combat import (
    WaterworksDeathSupportCombatProvider,
    WaterworksRoundCoordinator,
    WaterworksStormHitterCombatProvider,
    recover_waterworks_health_and_mana,
)


INTERACT_PATH = ["WorldView", "NPCRangeWin", "imgBackground"]
TEAM_UP_PATH = ["WorldView", "NPCRangeWin", "imgBackground", "TeamUpButton"]

SIGIL = XYZ(-3094.042724609375, -2871.328125, 28.588836669921875)
VORTEX = XYZ(-0.2865108251571655, 1295.6405029296875, -2.191925048828125)
PANEL = XYZ(-531.8331909179688, 1565.3702392578125, -2.1729736328125)
DOOR_APPROACH = XYZ(-1283.88623046875, 54.39327621459961, -2.152984619140625)
DOOR_WALK = XYZ(-1623.0023193359375, 64.78468322753906, -2.146209716796875)
DOOR_TRANSITION = XYZ(-2302.783935546875, 59.76271438598633, -2.144805908203125)
FIRST_LEVER = XYZ(-1121.5181884765625, -221.0887451171875, -48.924713134765625)
CLAM_FAIL = XYZ(6.771483421325684, 1666.4874267578125, -48.11810302734375)
LUSKA_APPROACH = XYZ(6.766003608703613, -1112.6260986328125, -82.77413940429688)
LUSKA_ROOM = XYZ(-16.66580581665039, -2551.23486328125, -98.26925659179688)
SECOND_LEVER = XYZ(273.3926086425781, -5027.939453125, -104.97079467773438)
THIRD_LEVER = XYZ(-1265.4151611328125, -199.41610717773438, -48.924835205078125)
EEL_LEVERS = [
    XYZ(923.9703369140625, -903.5765991210938, -48.03033447265625),
    XYZ(19.583152770996094, -1177.9984130859375, -48.118072509765625),
    XYZ(1120.718994140625, 124.44969177246094, -48.118072509765625),
    XYZ(-72.44757843017578, 1104.361328125, -48.118072509765625),
]
FOURTH_LEVER = XYZ(-1208.513427734375, -255.05764770507812, -48.924713134765625)
FINAL_EXIT = XYZ(50.38622283935547, -1481.5484619140625, -2.145050048828125)


class WaterworksRouteError(RuntimeError):
    pass


class WaterworksDuoRunner:
    def __init__(self, clients: List[Client]):
        by_title = {client.title.casefold(): client for client in clients}
        self.storm = by_title.get("p1")
        self.death = by_title.get("p2")
        if self.storm is None or self.death is None or len(clients) != 2:
            raise WaterworksRouteError(
                "Waterworks Duo Farm requires exactly two hooked clients: p1 Storm hitter and p2 Death support; "
                f"found {[client.title for client in clients]}"
            )
        self.clients = [self.storm, self.death]
        self.step = "not started"
        self.death_skip_minor = bool(getattr(self.storm, "waterworks_death_skip_minor_mobs", False))

    async def run(self) -> bool:
        logger.info(
            "Waterworks bot started; role assignment: p1=Storm hitter/route leader, "
            f"p2=Death support; death_skip_minor_mobs={self.death_skip_minor}."
        )
        await self._log_zones("start")
        try:
            await self._enter_sigil()
            await self._glurrup_and_opening()
            await self._first_tunnel()
            await self._clam_and_luska()
            await self._middle_tunnels()
            await self._eel_puzzle()
            await self._final_section()
            logger.info("Waterworks route completed successfully; both clients exited the instance.")
            return True
        except WaterworksRouteError as error:
            await self._log_zones("failure")
            logger.error(f"Waterworks route failure: step={self.step!r}, reason={error}.")
            return False
        except Exception:
            await self._log_zones("unexpected failure")
            logger.exception(f"Waterworks route failed unexpectedly at step={self.step!r}.")
            return False

    async def _set_step(self, label: str):
        self.step = label
        logger.info(f"Waterworks current route step: {label}.")
        await self._log_zones(label)

    async def _log_zones(self, context: str):
        zones: Dict[str, str] = {}
        for client in self.clients:
            try:
                zones[client.title] = await client.zone_name()
            except Exception as error:
                zones[client.title] = f"<unreadable:{type(error).__name__}>"
        logger.info(f"Waterworks zones: context={context!r}, zones={zones}.")

    async def _wait_until(self, predicate, timeout: float, interval: float = 0.25) -> bool:
        deadline = asyncio.get_running_loop().time() + timeout
        while asyncio.get_running_loop().time() < deadline:
            try:
                if await predicate():
                    return True
            except Exception:
                pass
            await asyncio.sleep(interval)
        try:
            return bool(await predicate())
        except Exception:
            return False

    async def _teleport(self, clients: Iterable[Client], position: XYZ):
        await asyncio.gather(*(client.teleport(position) for client in clients))
        await asyncio.sleep(0.25)

    async def _wait_zone_changes(self, before: Dict[str, str], timeout: float = 25.0) -> bool:
        async def changed_and_loaded():
            for client in self.clients:
                if await client.is_loading():
                    return False
                if await client.zone_name() == before[client.title]:
                    return False
            return True

        return await self._wait_until(changed_and_loaded, timeout)

    async def _raise_if_partial_transition(self, before: Dict[str, str], label: str):
        after = {client.title: await client.zone_name() for client in self.clients}
        changed = [title for title in before if after[title] != before[title]]
        if changed and len(changed) != len(self.clients):
            raise WaterworksRouteError(
                f"partial transition at {label!r}: changed={changed}, before={before}, after={after}"
            )

    async def _transition_at(self, label: str, position: XYZ, retries: int = 3):
        await self._set_step(label)
        for attempt in range(1, retries + 1):
            before = {client.title: await client.zone_name() for client in self.clients}
            logger.info(
                f"Waterworks zone transition attempt {attempt}/{retries}: step={label!r}, "
                f"before={before}, position={position}."
            )
            await self._teleport(self.clients, position)
            if await self._wait_zone_changes(before):
                logger.info(f"Waterworks zone transition completed: step={label!r}, attempt={attempt}/{retries}.")
                return
            await self._raise_if_partial_transition(before, label)
        raise WaterworksRouteError(f"zone transition {label!r} timed out after {retries} attempts")

    async def _quest_transition(self, label: str, retries: int = 3):
        await self._set_step(label)
        for attempt in range(1, retries + 1):
            before = {client.title: await client.zone_name() for client in self.clients}
            try:
                quest_position = await self.storm.quest_position.position()
            except Exception as error:
                logger.warning(
                    f"Waterworks quest transition could not read p1 objective on attempt {attempt}/{retries}: "
                    f"{type(error).__name__}: {error}."
                )
                await asyncio.sleep(1)
                continue
            logger.info(
                f"Waterworks quest transition attempt {attempt}/{retries}: step={label!r}, "
                f"before={before}, objective={quest_position}."
            )
            try:
                await asyncio.wait_for(
                    asyncio.gather(*(navmap_tp(client, quest_position) for client in self.clients)),
                    timeout=12.0,
                )
            except asyncio.TimeoutError:
                logger.warning(
                    f"Waterworks quest navigation timed out on attempt {attempt}/{retries}; "
                    "checking whether the zone transition still completed."
                )
            if await self._wait_zone_changes(before):
                logger.info(f"Waterworks quest transition completed: step={label!r}.")
                return
            await self._raise_if_partial_transition(before, label)
        raise WaterworksRouteError(f"quest transition {label!r} timed out after {retries} attempts")

    async def _walk_storm(self, label: str, position: XYZ, timeout: float = 12.0):
        await self._set_step(label)
        try:
            await asyncio.wait_for(self.storm.goto(position.x, position.y), timeout=timeout)
        except asyncio.TimeoutError:
            raise WaterworksRouteError(f"walking to {label!r} exceeded {timeout}s")
        await self.death.teleport(await self.storm.body.position())

    async def _interact_at(
        self,
        label: str,
        position: XYZ,
        clients: Optional[List[Client]] = None,
        presses: int = 3,
        require_prompt: bool = True,
    ):
        await self._set_step(label)
        actors = clients or [self.storm]
        for attempt in range(1, 4):
            await self._teleport(actors, position)
            prompt = await self._wait_until(
                lambda: is_visible_by_path(actors[0], INTERACT_PATH),
                2.0,
            )
            logger.info(
                f"Waterworks interaction check: step={label!r}, attempt={attempt}/3, "
                f"prompt_visible={prompt}, actors={[client.title for client in actors]}."
            )
            if not prompt and require_prompt:
                continue
            for _ in range(presses):
                await asyncio.gather(*(client.send_key(Keycode.X, 0.1) for client in actors))
                await asyncio.sleep(0.15)
            logger.info(f"Waterworks panel/lever interaction completed: step={label!r}, attempt={attempt}/3.")
            return
        raise WaterworksRouteError(f"interaction prompt for {label!r} was not found after bounded retries")

    async def _advance_dialogue(self, label: str, max_presses: int = 15):
        await self._set_step(label)
        observed = await is_visible_by_path(self.storm, dialog_window_path)
        for press in range(1, max_presses + 1):
            visible = await is_visible_by_path(self.storm, dialog_window_path)
            if not visible:
                if observed:
                    logger.info(f"Waterworks dialogue completed: step={label!r}, presses={press - 1}.")
                    return
                await asyncio.sleep(0.25)
                continue
            observed = True
            if not await is_visible_by_path(self.storm, advance_dialog_path):
                raise WaterworksRouteError(
                    f"dialogue {label!r} is visible but its advance button is unavailable"
                )
            await click_window_by_path(self.storm, advance_dialog_path, True)
            await asyncio.sleep(0.3)
        if observed:
            raise WaterworksRouteError(f"dialogue {label!r} remained open after {max_presses} advances")
        logger.info(
            f"Waterworks dialogue {label!r} was not observed after interaction; treating it as completed "
            "because Auto Dialogue or the game may have advanced it before the bounded observer saw it."
        )

    async def _fight(self, label: str, entity_name: str = "closestmob", major: bool = False):
        await self._set_step(f"combat: {label}")
        logger.info(
            f"Waterworks combat entry: label={label!r}, entity={entity_name!r}, "
            f"Storm_enters_first=True, Death_required={major or not self.death_skip_minor}."
        )

        async def wait_battle(client: Client, timeout: float = 12.0) -> bool:
            return await self._wait_until(client.in_battle, timeout)

        if not await self.storm.in_battle():
            for attempt in range(1, 4):
                entity = None
                if entity_name != "closestmob":
                    entity = await self.storm.find_closest_by_vague_name(entity_name)
                if entity is None:
                    entity = await SprintyClient(self.storm).find_closest_mob()
                if entity is None:
                    logger.warning(
                        f"Waterworks fight {label!r}: no matching entity on entry attempt {attempt}/3."
                    )
                    await asyncio.sleep(1)
                    continue
                await self.storm.teleport(await entity.location())
                if await wait_battle(self.storm):
                    break
            if not await self.storm.in_battle():
                raise WaterworksRouteError(f"p1 Storm failed to enter fight {label!r}")
        logger.info(f"Waterworks fight {label!r}: p1 Storm entered first.")

        join_death = major or not self.death_skip_minor or await self.death.in_battle()
        if join_death and not await self.death.in_battle():
            for attempt in range(1, 4):
                await self.death.teleport(await self.storm.body.position())
                if await wait_battle(self.death, 8.0):
                    break
                logger.warning(f"Waterworks fight {label!r}: p2 Death join attempt {attempt}/3 failed.")
            if not await self.death.in_battle():
                raise WaterworksRouteError(f"p2 Death failed to join required fight {label!r}")

        coordinator = WaterworksRoundCoordinator(label)
        logger.info(
            f"Waterworks cheat detection: fight={label!r}, Luska={coordinator.is_luska_fight}, "
            f"Sylster={coordinator.is_sylster_fight}."
        )
        combat_tasks = [
            SprintyCombat(
                self.storm,
                WaterworksStormHitterCombatProvider(coordinator=coordinator),
                True,
            ).wait_for_combat()
        ]
        if join_death:
            combat_tasks.append(
                SprintyCombat(
                    self.death,
                    WaterworksDeathSupportCombatProvider(coordinator=coordinator),
                    True,
                ).wait_for_combat()
            )
        combat_timeout = float(getattr(self.storm, "waterworks_combat_timeout_seconds", 600.0) or 600.0)
        try:
            await asyncio.wait_for(asyncio.gather(*combat_tasks), timeout=combat_timeout)
        except asyncio.TimeoutError:
            raise WaterworksRouteError(
                f"combat {label!r} exceeded configured timeout={combat_timeout}s"
            )
        logger.info(f"Waterworks combat completed: label={label!r}.")
        if major:
            recovered = await recover_waterworks_health_and_mana(self.clients, label)
            if not recovered:
                raise WaterworksRouteError(f"health recovery failed after major fight {label!r}")

    async def _enter_sigil(self):
        await self._set_step("enter Waterworks sigil from Crab Alley")
        for attempt in range(1, 4):
            before = {client.title: await client.zone_name() for client in self.clients}
            await self._teleport(self.clients, SIGIL)
            prompt = await self._wait_until(
                lambda: is_visible_by_path(self.storm, TEAM_UP_PATH),
                3.0,
            )
            logger.info(
                f"Waterworks sigil attempt {attempt}/3: TeamUpButton_visible={prompt}, before={before}."
            )
            if not prompt:
                continue
            await asyncio.gather(*(client.send_key(Keycode.X, 0.1) for client in self.clients))
            await asyncio.sleep(7)
            for _ in range(2):
                await asyncio.gather(*(client.send_key(Keycode.X, 0.1) for client in self.clients))
                await asyncio.sleep(0.2)
            if await self._wait_zone_changes(before, 30.0):
                logger.info("Waterworks sigil entered successfully.")
                return
            await self._raise_if_partial_transition(before, "Waterworks sigil entry")
        raise WaterworksRouteError("Waterworks sigil entry failed after 3 bounded attempts")

    async def _glurrup_and_opening(self):
        await self._set_step("talk to Glurrup")
        objective = await self.storm.quest_position.position()
        try:
            await asyncio.wait_for(navmap_tp(self.storm, objective), timeout=12.0)
        except asyncio.TimeoutError:
            raise WaterworksRouteError("Glurrup navigation exceeded 12 seconds")
        if not await self._wait_until(lambda: is_visible_by_path(self.storm, INTERACT_PATH), 5.0):
            raise WaterworksRouteError("Glurrup interaction prompt was not detected")
        await self.storm.send_key(Keycode.X, 0.1)
        await asyncio.sleep(0.4)
        await self._advance_dialogue("complete Glurrup dialogue")
        await self._walk_storm("walk through opening vortex", VORTEX)
        await self._interact_at("activate opening panel", PANEL)
        await self._set_step("approach first tunnel door")
        await self._teleport(self.clients, DOOR_APPROACH)
        await self._walk_storm("walk through first tunnel door", DOOR_WALK)
        await self._transition_at("enter first tunnel", DOOR_TRANSITION)

    async def _first_tunnel(self):
        await self._quest_transition("enter first lever room")
        await self._fight("First Tunnel Mob")
        await self._interact_at("pull first lever", FIRST_LEVER, presses=4)
        await self._quest_transition("leave first lever room")
        await self._quest_transition("continue toward clam room")
        await self._quest_transition("enter clam room")

    async def _clam_and_luska(self):
        logger.info(
            "Waterworks clam puzzle strategy: intentionally triggering the known failure encounter for route reliability."
        )
        await self._interact_at("intentionally fail clam puzzle", CLAM_FAIL, presses=1)
        await self._fight("Clam Puzzle Failure Mob")
        await self._quest_transition("leave clam room toward Luska")
        for transition_number in range(1, 3):
            try:
                await self._quest_transition(f"Luska approach transition {transition_number}", retries=1)
            except WaterworksRouteError:
                logger.info(
                    f"Waterworks optional Luska approach transition {transition_number} did not change zone; "
                    "continuing to the supplied room coordinates."
                )
                break
        await self._walk_storm("walk to Luska spawn trigger", LUSKA_APPROACH)
        await self._teleport(self.clients, LUSKA_ROOM)
        await self._fight("Luska Charmbeak", "Luska", major=True)
        await self._interact_at("pull second lever after Luska", SECOND_LEVER)

    async def _middle_tunnels(self):
        await self._quest_transition("exit Luska room 1")
        await self._quest_transition("exit Luska room 2")
        await self._quest_transition("enter middle tunnel room")
        await self._quest_transition("enter third lever room")
        await self._fight("Middle Tunnel Mob")
        await self._interact_at("pull third lever", THIRD_LEVER)
        await self._quest_transition("leave third lever room 1")
        await self._quest_transition("leave third lever room 2")
        await self._quest_transition("enter eel lever puzzle")

    async def _eel_puzzle(self):
        await self._set_step("solve follow-the-leader eel lever puzzle")
        for index, lever in enumerate(EEL_LEVERS, start=1):
            await self._interact_at(
                f"eel puzzle lever {index}",
                lever,
                presses=6,
            )
            await asyncio.sleep(2.5 if index < len(EEL_LEVERS) else 0.5)
        logger.info(
            "Waterworks eel lever sequence completed using the supplied Discord-route coordinates; "
            "the client API exposes no authoritative puzzle-success flag. Any spawned eels are handled next."
        )
        if await self._wait_until(self.storm.in_battle, 3.0):
            await self._fight("Eel Puzzle Failure Mob")
        if not await recover_waterworks_health_and_mana(self.clients, "eel lever health area"):
            raise WaterworksRouteError("recovery failed in eel lever health area")

    async def _final_section(self):
        await self._quest_transition("enter fourth lever room")
        await self._fight("Final Tunnel Mob")
        await self._interact_at("pull fourth lever", FOURTH_LEVER)
        await self._quest_transition("leave fourth lever room")
        if not await recover_waterworks_health_and_mana(self.clients, "pre-final health area"):
            raise WaterworksRouteError("pre-final recovery failed")
        await self._quest_transition("return to opening hall")
        await self._interact_at("activate final opening panel", PANEL)
        await self._fight("Sylster Glowstorm Final", "Tri-Gauntlet-Angler", major=True)
        await self._transition_at("exit Waterworks instance", FINAL_EXIT)


async def run_waterworks_duo_farm(clients: List[Client]) -> bool:
    return await WaterworksDuoRunner(clients).run()
