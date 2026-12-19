import asyncio
from typing import Dict, List

from loguru import logger
from wizwalker import Client, Keycode, XYZ
from wizwalker.extensions.wizsprinter.sprinty_combat import SprintyCombat

from src.paths import cancel_chest_roll_path, dungeon_warning_path, team_up_button_path
from src.sister_sanderson_combat import (
    SisterSandersonRoundCoordinator,
    SisterSandersonStormCombatProvider,
    SisterSandersonSupportCombatProvider,
)
from src.sprinty_client import SprintyClient
from src.teleport_math import calc_Distance, calc_FrontalVector
from src.utils import click_window_by_path, is_visible_by_path


DEATH_SCHOOL_ID = 78318724
STORM_SCHOOL_ID = 83375795
LIFE_SCHOOL_ID = 2330892
COMBAT_TIMEOUT_SECONDS = 600.0


class SisterSandersonRouteError(RuntimeError):
    pass


class SisterSandersonTrioRunner:
    def __init__(self, clients: List[Client]):
        by_title = {client.title.casefold(): client for client in clients}
        self.death = by_title.get("p1")
        self.storm = by_title.get("p2")
        self.life = by_title.get("p3")
        if self.death is None or self.storm is None or self.life is None or len(clients) != 3:
            raise SisterSandersonRouteError(
                "Sister Sanderson Trio Farm requires exactly three hooked clients: "
                f"p1 Death, p2 Storm, p3 Life; found {[client.title for client in clients]}."
            )
        self.clients = [self.death, self.storm, self.life]
        self.outside_positions: Dict[str, XYZ] = {}
        self.outside_zone = ""
        self.cycle = 0

    async def run(self) -> bool:
        logger.info(
            "Sister Sanderson Trio Farm started: p1=Death support/first entry, "
            "p3=Life support/second entry, p2=Storm hitter/last entry."
        )
        try:
            await self._validate_start()
            while True:
                self.cycle += 1
                logger.info(f"Sister Sanderson farm cycle {self.cycle} starting.")
                await self._enter_sigil()
                entry_positions = {
                    client.title: await client.body.position() for client in self.clients
                }
                forward_positions = {
                    client.title: await calc_FrontalVector(
                        client,
                        speed_constant=200,
                        speed_adjusted=False,
                    )
                    for client in self.clients
                }
                await self._enter_combat_in_order()
                await self._run_combat()
                await self._close_second_chance_chests()
                await self._exit_instance(entry_positions, forward_positions)
                await self._recover_outside_health()
                await self._return_to_sigil_positions()
                logger.info(f"Sister Sanderson farm cycle {self.cycle} completed; preparing next entry.")
                await asyncio.sleep(1.0)
        except asyncio.CancelledError:
            logger.warning(
                "Sister Sanderson Trio Farm received task cancellation. The runner did not finish its current "
                "combat/exit/healing cycle; check the preceding log for the cancellation source."
            )
            raise
        except SisterSandersonRouteError as error:
            await self._log_state("bounded route failure")
            logger.error(
                f"Sister Sanderson Trio Farm stopped: cycle={self.cycle}, reason={error}."
            )
            return False
        except Exception:
            await self._log_state("unexpected route failure")
            logger.exception(
                f"Sister Sanderson Trio Farm failed unexpectedly during cycle={self.cycle}."
            )
            return False

    async def _wait_until(self, predicate, timeout: float, interval: float = 0.2) -> bool:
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

    async def _log_state(self, context: str):
        state = {}
        for client in self.clients:
            try:
                state[client.title] = {
                    "zone": await client.zone_name(),
                    "loading": await client.is_loading(),
                    "battle": await client.in_battle(),
                    "position": await client.body.position(),
                }
            except Exception as error:
                state[client.title] = {"error": f"{type(error).__name__}: {error}"}
        logger.info(f"Sister Sanderson state: context={context!r}, clients={state}.")

    async def _validate_start(self):
        if any(bool(getattr(client, "use_team_up", False)) for client in self.clients):
            raise SisterSandersonRouteError(
                "Use Team Up is enabled. Disable it so the private p1/p3/p2 entry order remains deterministic."
            )
        zones = {client.title: await client.zone_name() for client in self.clients}
        if len(set(zones.values())) != 1:
            raise SisterSandersonRouteError(
                f"all three clients must start together at the Sister Sanderson sigil; zones={zones}"
            )
        self.outside_zone = zones[self.death.title]
        self.outside_positions = {
            client.title: await client.body.position() for client in self.clients
        }
        expected_schools = {
            self.death.title: DEATH_SCHOOL_ID,
            self.storm.title: STORM_SCHOOL_ID,
            self.life.title: LIFE_SCHOOL_ID,
        }
        readable_schools = {}
        for client in self.clients:
            try:
                readable_schools[client.title] = await client.stats.school_id()
            except Exception as error:
                readable_schools[client.title] = f"unreadable:{type(error).__name__}"
        mismatches = {
            title: (readable_schools[title], expected)
            for title, expected in expected_schools.items()
            if isinstance(readable_schools[title], int) and readable_schools[title] != expected
        }
        if mismatches:
            raise SisterSandersonRouteError(
                f"client schools do not match p1 Death, p2 Storm, p3 Life: {mismatches}"
            )
        prompt = await self._wait_until(
            lambda: is_visible_by_path(self.death, team_up_button_path),
            3.0,
        )
        logger.info(
            f"Sister Sanderson start validated: outside_zone={self.outside_zone!r}, "
            f"positions={self.outside_positions}, schools={readable_schools}, "
            f"TeamUpButton_visible_on_p1={prompt}."
        )
        if not prompt:
            raise SisterSandersonRouteError(
                "the Sister Sanderson sigil prompt was not visible on p1; stand all clients on the sigil first"
            )

    async def _enter_sigil(self):
        for attempt in range(1, 4):
            before = {client.title: await client.zone_name() for client in self.clients}
            await asyncio.gather(*(
                client.teleport(self.outside_positions[client.title]) for client in self.clients
            ))
            async def every_prompt_visible():
                return all([
                    await is_visible_by_path(client, team_up_button_path)
                    for client in self.clients
                ])

            prompt_ready = await self._wait_until(every_prompt_visible, 3.0, interval=0.2)
            prompt_states = {
                client.title: await is_visible_by_path(client, team_up_button_path)
                for client in self.clients
            }
            logger.info(
                f"Sister Sanderson sigil entry attempt {attempt}/3: before={before}, "
                f"prompt_ready={prompt_ready}, prompts={prompt_states}."
            )
            if not prompt_ready:
                await asyncio.sleep(1.0)
                continue
            await asyncio.gather(*(client.send_key(Keycode.X, 0.1) for client in self.clients))
            await asyncio.sleep(7.0)
            for client in self.clients:
                if await is_visible_by_path(client, dungeon_warning_path):
                    logger.info(f"Sister Sanderson accepting dungeon warning on {client.title}.")
                    await click_window_by_path(client, dungeon_warning_path)
            await asyncio.sleep(0.5)
            await asyncio.gather(*(client.send_key(Keycode.X, 0.1) for client in self.clients))
            if await self._wait_all_zone_changed(before, 30.0):
                await self._log_state(f"entered sigil on attempt {attempt}")
                return
            after = {client.title: await client.zone_name() for client in self.clients}
            changed = [title for title in before if after[title] != before[title]]
            if changed and len(changed) != len(self.clients):
                raise SisterSandersonRouteError(
                    f"partial sigil entry cannot be safely recovered: changed={changed}, before={before}, after={after}"
                )
        raise SisterSandersonRouteError("sigil entry failed after three bounded attempts")

    async def _wait_all_zone_changed(self, before: Dict[str, str], timeout: float) -> bool:
        async def changed_and_loaded():
            for client in self.clients:
                if await client.is_loading() or await client.zone_name() == before[client.title]:
                    return False
            return True

        return await self._wait_until(changed_and_loaded, timeout)

    async def _enter_combat_in_order(self):
        await asyncio.sleep(1.5)
        entity = await SprintyClient(self.death).find_closest_by_vague_name("Sister Sanderson")
        detection = "Sister Sanderson name match"
        if entity is None:
            entity = await SprintyClient(self.death).find_closest_mob()
            detection = "closest mob fallback"
        if entity is None:
            raise SisterSandersonRouteError("no Sister Sanderson or fallback combat entity was found")
        try:
            entity_name = await entity.object_name()
        except Exception:
            entity_name = "<unreadable>"
        target_position = await entity.location()
        logger.info(
            f"Sister Sanderson combat entry target: detection={detection}, object_name={entity_name!r}, "
            f"position={target_position}; required_order=p1 Death -> p3 Life -> p2 Storm."
        )

        await self.death.teleport(target_position)
        if not await self._wait_until(self.death.in_battle, 12.0):
            raise SisterSandersonRouteError("p1 Death did not enter combat first")
        logger.info("Sister Sanderson combat order proof: p1 Death entered first.")

        await asyncio.sleep(0.45)
        await self.life.teleport(await self.death.body.position())
        if not await self._wait_until(self.life.in_battle, 8.0):
            raise SisterSandersonRouteError("p3 Life did not enter combat second")
        logger.info("Sister Sanderson combat order proof: p3 Life entered second.")

        await asyncio.sleep(0.45)
        await self.storm.teleport(await self.death.body.position())
        if not await self._wait_until(self.storm.in_battle, 8.0):
            raise SisterSandersonRouteError("p2 Storm did not enter combat last")
        logger.info("Sister Sanderson combat order proof: p2 Storm entered last.")
        await self._log_state("all clients joined combat")

    async def _run_combat(self):
        coordinator = SisterSandersonRoundCoordinator(enforce_phase_barrier=True)
        tasks = [
            SprintyCombat(
                self.death,
                SisterSandersonSupportCombatProvider("death", coordinator=coordinator),
                True,
            ).wait_for_combat(),
            SprintyCombat(
                self.storm,
                SisterSandersonStormCombatProvider(coordinator=coordinator),
                True,
            ).wait_for_combat(),
            SprintyCombat(
                self.life,
                SisterSandersonSupportCombatProvider("life", coordinator=coordinator),
                True,
            ).wait_for_combat(),
        ]
        try:
            await asyncio.wait_for(
                asyncio.gather(*tasks),
                timeout=COMBAT_TIMEOUT_SECONDS,
            )
        except asyncio.TimeoutError:
            raise SisterSandersonRouteError(
                "combat exceeded the bounded ten-minute timeout"
            )
        logger.info(
            f"Sister Sanderson combat completed; final scripted phase state={coordinator.completed_phases}."
        )

    async def _close_second_chance_chests(self):
        for client in self.clients:
            if await is_visible_by_path(client, cancel_chest_roll_path):
                logger.info(f"Sister Sanderson closing second-chance chest UI on {client.title}.")
                await click_window_by_path(client, cancel_chest_roll_path)
        await asyncio.sleep(0.4)

    async def _exit_instance(
        self,
        entry_positions: Dict[str, XYZ],
        forward_positions: Dict[str, XYZ],
    ):
        before = {client.title: await client.zone_name() for client in self.clients}

        async def exit_client(client: Client):
            for attempt in range(1, 4):
                await client.goto(
                    forward_positions[client.title].x,
                    forward_positions[client.title].y,
                )
                await asyncio.sleep(0.1)
                await client.goto(
                    entry_positions[client.title].x,
                    entry_positions[client.title].y,
                )
                outward = await calc_FrontalVector(
                    client,
                    speed_constant=580,
                    speed_adjusted=False,
                )
                logger.info(
                    f"Sister Sanderson exit attempt {attempt}/3 for {client.title}: "
                    f"entry={entry_positions[client.title]}, outward={outward}."
                )
                await client.goto(outward.x, outward.y)
                if await self._wait_until(client.is_loading, 4.0):
                    await self._wait_until(lambda: self._loaded(client), 25.0)
                    return
            raise SisterSandersonRouteError(
                f"{client.title} could not trigger the one-room sigil exit after three attempts"
            )

        await asyncio.gather(*(exit_client(client) for client in self.clients))
        after = {client.title: await client.zone_name() for client in self.clients}
        if any(after[client.title] == before[client.title] for client in self.clients):
            raise SisterSandersonRouteError(
                f"one or more clients remained inside after exit: before={before}, after={after}"
            )
        logger.info(f"Sister Sanderson instance exited successfully: zones={after}.")

    async def _loaded(self, client: Client) -> bool:
        return not await client.is_loading()

    async def _health_state(self, client: Client):
        current = int(await client.stats.current_hitpoints())
        maximum = int(await client.stats.max_hitpoints())
        return current, maximum

    async def _recover_outside_health(self):
        logger.info(
            "Sister Sanderson outside recovery started; every client must reach exact maximum health "
            "before the next sigil entry."
        )
        for client in self.clients:
            await self._recover_client_health(client)
        final_health = {
            client.title: await self._health_state(client) for client in self.clients
        }
        logger.info(f"Sister Sanderson outside recovery final verification: health={final_health}.")
        incomplete = {
            title: state for title, state in final_health.items()
            if state[1] <= 0 or state[0] < state[1]
        }
        if incomplete:
            raise SisterSandersonRouteError(
                f"refusing to re-enter because clients are not at full health: {incomplete}"
            )

    async def _recover_client_health(self, client: Client):
        deadline = asyncio.get_running_loop().time() + 60.0
        visited_ids = set()
        anchor_refresh_used = False
        attempts = 0
        while asyncio.get_running_loop().time() < deadline:
            current, maximum = await self._health_state(client)
            logger.info(
                f"Sister Sanderson outside health check: client={client.title}, "
                f"health={current}/{maximum}, visited_wisps={len(visited_ids)}, attempts={attempts}."
            )
            if maximum > 0 and current >= maximum:
                logger.info(
                    f"Sister Sanderson outside recovery complete for {client.title}: "
                    f"health={current}/{maximum}."
                )
                return

            sprinter = SprintyClient(client)
            wisps = await sprinter.get_health_wisps(visited_ids)
            origin = await client.body.position()
            candidates = []
            for wisp in wisps:
                try:
                    wisp_id = await wisp.global_id_full()
                    position = await wisp.location()
                    candidates.append((calc_Distance(origin, position), wisp_id, position))
                except Exception as error:
                    logger.debug(
                        f"Sister Sanderson could not inspect a health wisp for {client.title}: "
                        f"{type(error).__name__}: {error}."
                    )
            candidates.sort(key=lambda candidate: candidate[0])
            logger.info(
                f"Sister Sanderson outside wisp scan: client={client.title}, "
                f"candidate_count={len(candidates)}, "
                f"nearest_distances={[round(candidate[0], 1) for candidate in candidates[:8]]}."
            )

            if not candidates:
                if not anchor_refresh_used:
                    anchor_refresh_used = True
                    logger.info(
                        f"Sister Sanderson found no loaded health wisps for {client.title}; "
                        "returning to its recorded outside sigil anchor once to refresh nearby entities."
                    )
                    await client.teleport(self.outside_positions[client.title])
                    await asyncio.sleep(1.0)
                    continue
                await asyncio.sleep(1.0)
                continue

            distance, wisp_id, position = candidates[0]
            visited_ids.add(wisp_id)
            attempts += 1
            before = current
            logger.info(
                f"Sister Sanderson collecting health wisp: client={client.title}, id={wisp_id}, "
                f"distance={distance:.1f}, position={position}, health_before={before}/{maximum}."
            )
            await client.teleport(position)

            async def health_increased_or_full():
                refreshed, refreshed_maximum = await self._health_state(client)
                return refreshed > before or (
                    refreshed_maximum > 0 and refreshed >= refreshed_maximum
                )

            changed = await self._wait_until(health_increased_or_full, 2.0, interval=0.1)
            after, after_maximum = await self._health_state(client)
            logger.info(
                f"Sister Sanderson health wisp result: client={client.title}, id={wisp_id}, "
                f"health_changed={changed}, health_after={after}/{after_maximum}."
            )
            await asyncio.sleep(0.15)

        current, maximum = await self._health_state(client)
        raise SisterSandersonRouteError(
            f"{client.title} did not reach full health within 60 seconds of bounded outside wisp collection; "
            f"health={current}/{maximum}, attempted_wisps={attempts}"
        )

    async def _return_to_sigil_positions(self):
        zones = {client.title: await client.zone_name() for client in self.clients}
        if any(zone != self.outside_zone for zone in zones.values()):
            raise SisterSandersonRouteError(
                f"clients did not return to the recorded outside zone {self.outside_zone!r}: {zones}"
            )
        await asyncio.gather(*(
            client.teleport(self.outside_positions[client.title]) for client in self.clients
        ))

        async def every_prompt_visible():
            return all([
                await is_visible_by_path(client, team_up_button_path)
                for client in self.clients
            ])

        prompt_ready = await self._wait_until(every_prompt_visible, 4.0, interval=0.2)
        prompts = {
            client.title: await is_visible_by_path(client, team_up_button_path)
            for client in self.clients
        }
        logger.info(
            f"Sister Sanderson clients returned to recorded sigil positions; "
            f"prompt_ready={prompt_ready}, prompts={prompts}."
        )
        if not prompt_ready:
            logger.warning(
                "Sister Sanderson sigil prompts were not simultaneously visible after the return wait; "
                f"prompts={prompts}. Deferring recovery to the next cycle's three bounded entry attempts "
                "instead of stopping the farm early."
            )


async def run_sister_sanderson_trio_farm(clients: List[Client]) -> bool:
    try:
        runner = SisterSandersonTrioRunner(clients)
    except SisterSandersonRouteError as error:
        logger.error(f"Sister Sanderson Trio Farm setup failed: {error}.")
        return False
    return await runner.run()
