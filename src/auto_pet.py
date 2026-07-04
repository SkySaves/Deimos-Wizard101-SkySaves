import asyncio
import ctypes
import traceback
from asyncio import CancelledError

from loguru import logger
from pymem.exception import MemoryReadError
from wizwalker import HookAlreadyActivated, HookNotActive, HookNotReady, Client, Keycode, XYZ
from wizwalker.utils import get_foreground_window
from wizwalker.memory import HookHandler, SimpleHook

from src.dance_game_hook import attempt_activate_dance_hook, attempt_deactivate_dance_hook
from src.paths import *
from src.teleport_math import navmap_tp
from src.utils import navigate_to_ravenwood, click_window_by_path, is_visible_by_path, navigate_to_commons_from_ravenwood, post_keys, get_window_from_path, safe_wait_for_zone_change, LoadingScreenNotFound, FriendBusyOrInstanceClosed, get_popup_title

_dance_moves_transtable = str.maketrans("abcd", "WDSA")
_DANCE_SCREEN_TIMEOUT = 20.0
_DANCE_ROUND_TIMEOUT = 25.0
_PET_REWARD_TIMEOUT = 30.0
_AUTO_PET_ENTRY_TIMEOUT = 30.0
_AUTO_PET_FEEDER_TIMEOUT = 20.0
_AUTO_PET_POST_FINISH_COOLDOWN_SECONDS = 3.0
_AUTO_PET_POST_FINISH_TIMEOUT_SECONDS = 8.0
_auto_pet_focus_lock = None


def _client_identity(client: Client):
    return {
        "label": client.title,
        "window_handle": getattr(client, "window_handle", None),
        "process_id": getattr(client, "process_id", None),
    }


def _focus_lock():
    global _auto_pet_focus_lock
    if _auto_pet_focus_lock is None:
        _auto_pet_focus_lock = asyncio.Lock()
    return _auto_pet_focus_lock


async def _window_focus_state(client: Client):
    handle = getattr(client, "window_handle", None)
    foreground_handle = get_foreground_window()
    minimized = None
    if handle:
        try:
            minimized = bool(ctypes.windll.user32.IsIconic(handle))
        except Exception:
            pass
    return {
        "target_window_handle": handle,
        "foreground_window_handle": foreground_handle,
        "is_foreground": bool(handle and foreground_handle == handle),
        "minimized": minimized,
    }


def _find_supported_keycode(*names: str):
    for name in names:
        keycode = getattr(Keycode, name, None)
        if keycode is not None:
            return keycode
    return None


async def _send_supported_key(
    client: Client,
    key_names: tuple[str, ...],
    stage: str,
    duration: float = 0.1,
    focus_client: bool = True,
):
    keycode = _find_supported_keycode(*key_names)
    if keycode is None:
        logger.warning(
            f"Auto Pet - Client {client.title}: Cannot send {stage}; none of the requested "
            f"Keycode names are supported: {key_names}. identity={_client_identity(client)}."
        )
        return False

    focus_before = await _window_focus_state(client)
    logger.info(
        f"Auto Pet - Client {client.title}: Sending {stage}; key_name={keycode.name}, "
        f"key_value={keycode.value}, duration={duration}, focus_requested={focus_client}, "
        f"focus_before={focus_before}, target_window_handle={getattr(client, 'window_handle', None)}."
    )
    try:
        if focus_client:
            async with _focus_lock():
                client.is_foreground = True
                await asyncio.sleep(0.2)
                await client.send_key(keycode, duration)
        else:
            await client.send_key(keycode, duration)
    except Exception:
        logger.exception(
            f"Auto Pet - Client {client.title}: Failed sending {stage}; key_name={keycode.name}, "
            f"key_value={keycode.value}, identity={_client_identity(client)}."
        )
        return False

    logger.info(
        f"Auto Pet - Client {client.title}: {stage} sent successfully; key_name={keycode.name}, "
        f"key_value={keycode.value}, focus_after={await _window_focus_state(client)}."
    )
    return True


async def _click_control(client: Client, path, method: str, stage: str):
    window = await get_window_from_path(client.root_window, path)
    if not window or not await window.is_visible():
        logger.warning(
            f"Auto Pet - Client {client.title}: Cannot click {stage}; control is not visible, "
            f"method={method}, path={path}, identity={_client_identity(client)}."
        )
        return False

    scaled_rectangle = await window.scale_to_client()
    center_x, center_y = scaled_rectangle.center()
    focus_before = await _window_focus_state(client)
    logger.info(
        f"Auto Pet - Client {client.title}: Clicking {stage}; method={method}, path={path}, "
        f"rectangle={scaled_rectangle}, rectangle_center=({center_x}, {center_y}), "
        f"focus_before={focus_before}, identity={_client_identity(client)}."
    )

    if method == "ui-path":
        await click_window_by_path(client, path)
    elif method == "rectangle-post":
        async with client.mouse_handler:
            await client.mouse_handler.click(
                center_x,
                center_y,
                sleep_duration=0.05,
                use_post=True,
            )
    elif method in {"focus-rectangle", "focus-rectangle-post"}:
        async with _focus_lock():
            client.is_foreground = True
            await asyncio.sleep(0.2)
            async with client.mouse_handler:
                await client.mouse_handler.click(
                    center_x,
                    center_y,
                    sleep_duration=0.05,
                    use_post=method.endswith("post"),
                )
    else:
        raise ValueError(f"Unknown Auto Pet click method: {method}")

    logger.info(
        f"Auto Pet - Client {client.title}: {stage} click sent; method={method}, "
        f"focus_after={await _window_focus_state(client)}."
    )
    return True


async def _wait_for_selection_transition(client: Client, timeout: float = 4.0):
    deadline = asyncio.get_running_loop().time() + timeout
    while asyncio.get_running_loop().time() < deadline:
        if not await is_visible_by_path(client, pet_feed_window_visible_path):
            return True
        if await is_visible_by_path(client, dance_game_action_textbox_path):
            return True
        await asyncio.sleep(0.1)
    return False


def _set_auto_pet_phase(client: Client, phase: str, cycle_number: int = 0, detail=None):
    client.auto_pet_phase = phase
    client.auto_pet_cycle = cycle_number
    client.auto_pet_phase_started_at = asyncio.get_running_loop().time()
    logger.info(
        f"Auto Pet - Client {client.title}: Phase={phase}, cycle={cycle_number}, "
        f"identity={_client_identity(client)}, detail={detail}."
    )


async def _wait_for_popup_title(client: Client, expected: str, timeout: float, phase: str):
    deadline = asyncio.get_running_loop().time() + timeout
    last_title = None
    while asyncio.get_running_loop().time() < deadline:
        last_title = await get_popup_title(client)
        if last_title == expected:
            return
        await asyncio.sleep(0.125)
    await _log_pet_ui_timeout(client, phase)
    raise TimeoutError(
        f"Auto Pet - Client {client.title}: timed out waiting for popup={expected!r}; "
        f"last_popup={last_title!r}"
    )


async def _collect_visible_ui_paths(window, path=None, results=None, depth=0):
    if path is None:
        path = []
    if results is None:
        results = []
    if depth >= 8 or len(results) >= 80:
        return results

    try:
        children = await window.children()
    except Exception:
        return results

    for child in children:
        if len(results) >= 80:
            break
        try:
            name = await child.name()
        except Exception:
            name = "<unreadable>"
        child_path = path + [name]
        try:
            if await child.is_visible():
                results.append("/".join(child_path))
        except Exception:
            pass
        await _collect_visible_ui_paths(child, child_path, results, depth + 1)
    return results


async def _collect_visible_ui_text_matches(
    window,
    keywords=("press x", "click to play"),
    path=None,
    results=None,
    visited=None,
    depth=0,
):
    if path is None:
        path = []
    if results is None:
        results = []
    if visited is None:
        visited = [0]
    if depth >= 8 or visited[0] >= 80 or len(results) >= 10:
        return results

    try:
        children = await window.children()
    except Exception:
        return results

    for child in children:
        if visited[0] >= 80 or len(results) >= 10:
            break
        visited[0] += 1
        try:
            name = await child.name()
        except Exception:
            name = "<unreadable>"
        child_path = path + [name]
        try:
            visible = await child.is_visible()
            text = await child.maybe_text() if visible else None
        except Exception:
            visible = False
            text = None
        normalized_text = str(text or "").casefold()
        if visible and any(keyword in normalized_text for keyword in keywords):
            results.append({"path": "/".join(child_path), "text": text})
        await _collect_visible_ui_text_matches(
            child,
            keywords,
            child_path,
            results,
            visited,
            depth + 1,
        )
    return results


async def _control_state(client: Client, path):
    window = await get_window_from_path(client.root_window, path)
    if not window:
        return {
            "path": path,
            "exists": False,
            "visible": False,
            "grayed": None,
            "checked": None,
            "clickable": False,
        }

    async def read(method, default=None):
        try:
            return await method()
        except Exception:
            return default

    visible = await read(window.is_visible, False)
    grayed = await read(window.is_control_grayed)
    checked = await read(window.maybe_checked)
    return {
        "path": path,
        "exists": True,
        "visible": visible,
        "grayed": grayed,
        "checked": checked,
        "clickable": bool(visible and grayed is False),
        "text": await read(window.maybe_text),
        "tip": await read(window.tip),
        "rectangle": str(await read(window.window_rectangle)),
        "alpha": await read(window.alpha),
        "disabled_alpha": await read(window.disabled_alpha),
    }


async def _wait_for_dance_selection_stable(client: Client, cycle_number: int, timeout: float = 8.0):
    logger.debug(
        f"Auto Pet - Client {client.title}: Cycle {cycle_number} waiting for stable Dance Game selection UI."
    )
    deadline = asyncio.get_running_loop().time() + timeout
    stable_reads = 0
    while asyncio.get_running_loop().time() < deadline:
        track_visible = await is_visible_by_path(client, pet_feed_window_visible_path)
        play_state = await _control_state(client, play_dance_game_button_path)
        if track_visible and play_state["visible"]:
            stable_reads += 1
            if stable_reads >= 3:
                logger.debug(
                    f"Auto Pet - Client {client.title}: Cycle {cycle_number} selection UI is stable; "
                    f"play_state={play_state}."
                )
                return
        else:
            stable_reads = 0
        await asyncio.sleep(0.15)

    await _log_pet_ui_timeout(client, f"Cycle {cycle_number} Dance Game selection UI")
    raise TimeoutError(f"Cycle {cycle_number} Dance Game selection UI did not stabilize")


async def ensure_dance_game_level_selected(client: Client, cycle_number: int, attempt: int):
    candidates = [await _control_state(client, path) for path in dance_game_level_paths]
    logger.info(
        f"Auto Pet - Client {client.title}: Cycle {cycle_number} level/map candidates "
        f"(attempt={attempt})={candidates}."
    )

    selectable = [state for state in candidates if state["visible"] and state["grayed"] is False]
    if not selectable:
        selectable = [state for state in candidates if state["visible"]]
    if not selectable:
        raise RuntimeError(f"Cycle {cycle_number} has no visible Dance Game level/map candidates")

    selected = selectable[0]
    logger.info(
        f"Auto Pet - Client {client.title}: Cycle {cycle_number} selecting level/map "
        f"path={selected['path']}, checked_before={selected['checked']}, "
        f"grayed_before={selected['grayed']}."
    )
    await click_window_by_path(client, selected["path"])
    await asyncio.sleep(0.45)

    selected_after = await _control_state(client, selected["path"])
    play_state = await _control_state(client, play_dance_game_button_path)
    logger.info(
        f"Auto Pet - Client {client.title}: Cycle {cycle_number} level/map selection applied; "
        f"selected_state={selected_after}, play_state={play_state}."
    )
    return selected_after, play_state


async def _start_dance_game_cycle(
    client: Client,
    cycle_number: int,
    max_attempts: int = 4,
    allow_fresh_reopen: bool = True,
):
    await _wait_for_dance_selection_stable(client, cycle_number)

    track_path = list(wizard_city_dance_game_path)
    track_state = await _control_state(client, track_path)
    logger.info(
        f"Auto Pet - Client {client.title}: Cycle {cycle_number} Dance Game track state={track_state}."
    )
    if track_state["visible"]:
        await click_window_by_path(client, track_path)
        await asyncio.sleep(0.35)
        logger.info(
            f"Auto Pet - Client {client.title}: Cycle {cycle_number} Dance Game track selected; "
            f"path={track_path}, identity={_client_identity(client)}."
        )
    else:
        logger.warning(
            f"Auto Pet - Client {client.title}: Cycle {cycle_number} Dance Game track control was not "
            "visible; continuing only because the Dance Game selection UI is already active."
        )

    click_methods = [
        "ui-path",
        "rectangle-post",
        "focus-rectangle",
        "focus-rectangle-post",
    ][:max_attempts]
    for attempt, click_method in enumerate(click_methods, start=1):
        selected_state, play_state = await ensure_dance_game_level_selected(
            client, cycle_number, attempt
        )
        if play_state["grayed"] is True:
            logger.warning(
                f"Auto Pet - Client {client.title}: Cycle {cycle_number} Play is disabled after "
                f"selecting {selected_state['path']}; reselecting level/map before retry."
            )
            continue
        if not play_state["visible"]:
            logger.warning(
                f"Auto Pet - Client {client.title}: Cycle {cycle_number} Play is not visible after "
                "level/map selection; retrying."
            )
            continue
        if play_state["grayed"] is None:
            logger.warning(
                f"Auto Pet - Client {client.title}: Cycle {cycle_number} Play grayed state was unreadable; "
                "clicking once only after explicit level/map selection."
            )

        await asyncio.sleep(0.35)
        logger.info(
            f"Auto Pet - Client {client.title}: Cycle {cycle_number} clicking Play after level/map "
            f"selection; method={click_method}, play_state={play_state}, "
            f"alternate_play_click={click_method != 'ui-path'}, identity={_client_identity(client)}."
        )
        try:
            click_sent = await _click_control(
                client,
                play_dance_game_button_path,
                click_method,
                f"Cycle {cycle_number} Play button",
            )
        except Exception:
            click_sent = False
            logger.exception(
                f"Auto Pet - Client {client.title}: Cycle {cycle_number} Play click method "
                f"{click_method!r} failed; continuing to the next bounded fallback."
            )
        transition_detected = False
        if click_sent:
            try:
                transition_detected = await _wait_for_selection_transition(client, timeout=4.0)
            except Exception:
                logger.exception(
                    f"Auto Pet - Client {client.title}: Cycle {cycle_number} transition verification "
                    f"failed after method={click_method}; treating the click as non-transitioning."
                )
        logger.info(
            f"Auto Pet - Client {client.title}: Cycle {cycle_number} Play click result; "
            f"attempt={attempt}, method={click_method}, click_sent={click_sent}, "
            f"transition_detected={transition_detected}."
        )
        if transition_detected:
            logger.info(
                f"Auto Pet - Client {client.title}: Cycle {cycle_number} Play transition started "
                f"using method={click_method}."
            )
            return True

        play_after = await _control_state(client, play_dance_game_button_path)
        logger.warning(
            f"Auto Pet - Client {client.title}: Cycle {cycle_number} Play click did not transition "
            f"(attempt={attempt}, method={click_method}, play_state_after={play_after}); "
            "reselecting level/map before the next distinct click method."
        )
        if cycle_number > 1 and attempt == 1 and allow_fresh_reopen:
            logger.warning(
                f"Auto Pet - Client {client.title}: Cycle {cycle_number} Play inert detected on the "
                "first post-cycle attempt; attempting one full close/reopen before additional "
                "mouse or X methods."
            )
            refreshed = await _refresh_dance_selection(
                client,
                cycle_number,
                reason="first post-cycle Play attempt was inert",
                reopen=True,
            )
            logger.info(
                f"Auto Pet - Client {client.title}: Cycle {cycle_number} full refresh/reopen "
                f"result={refreshed}."
            )
            if not refreshed:
                client.auto_pet_stop_reason = (
                    "Dance Game selection UI stuck/inert; fresh reopen failed"
                )
                return False
            return await _start_dance_game_cycle(
                client,
                cycle_number,
                max_attempts=max_attempts,
                allow_fresh_reopen=False,
            )

    play_prompt_matches = await _collect_visible_ui_text_matches(client.root_window)
    logger.info(
        f"Auto Pet - Client {client.title}: Cycle {cycle_number} mouse Play methods exhausted; "
        f"X fallback attempted_next=True, press_x_prompt_detected={bool(play_prompt_matches)}, "
        f"prompt_matches={play_prompt_matches}, x_input_backend='client.send_key (same as bot sendkey)', "
        f"identity={_client_identity(client)}."
    )
    x_key = _find_supported_keycode("X")
    if x_key is None:
        logger.warning(
            f"Auto Pet - Client {client.title}: Cycle {cycle_number} X fallback is unsupported by "
            "the active Keycode enum."
        )
    else:
        for x_attempt in range(1, 3):
            if not await is_visible_by_path(client, pet_feed_window_visible_path):
                return True
            x_sent = await _send_supported_key(
                client,
                ("X",),
                f"Cycle {cycle_number} Play interact-key fallback",
            )
            transition_detected = False
            if x_sent:
                try:
                    transition_detected = await _wait_for_selection_transition(
                        client,
                        timeout=4.0,
                    )
                except Exception:
                    logger.exception(
                        f"Auto Pet - Client {client.title}: Cycle {cycle_number} transition "
                        f"verification failed after X fallback attempt={x_attempt}; treating it "
                        "as non-transitioning and continuing bounded recovery."
                    )
            logger.info(
                f"Auto Pet - Client {client.title}: Cycle {cycle_number} X Play fallback result; "
                f"attempt={x_attempt}, key_name={x_key.name}, key_value={x_key.value}, "
                f"transition_detected={transition_detected}."
            )
            if transition_detected:
                logger.info(
                    f"Auto Pet - Client {client.title}: Cycle {cycle_number} Play transition started "
                    "using interact-key X fallback."
                )
                return True
            if x_attempt == 1:
                await asyncio.sleep(0.35)

    await _log_pet_ui_timeout(client, f"Cycle {cycle_number} enabled Play transition")
    client.auto_pet_stop_reason = "Dance Game selection UI stuck/inert; could not start"
    logger.error(
        f"Auto Pet - Client {client.title}: Cycle {cycle_number} stuck/inert UI detected; Play remained "
        f"visible after distinct methods={click_methods}. Stopping this client gracefully."
    )
    return False


async def _pet_ui_debug_state(client: Client):
    known_paths = {
        "track_selection": pet_feed_window_visible_path,
        "play_button": play_dance_game_button_path,
        "cancel_button": pet_feed_window_cancel_button_path,
        "skip_button": skip_pet_game_button_path,
        "dance_action": dance_game_action_textbox_path,
        "reward_screen": won_pet_game_rewards_window_path,
        "reward_next": won_pet_game_continue_and_feed_button_path,
        "snack_zero": won_first_pet_snack_path,
        "finish_button": won_finish_pet_button,
    }
    visible = {}
    for name, path in known_paths.items():
        try:
            visible[name] = await is_visible_by_path(client, path)
        except Exception as error:
            visible[name] = f"error:{type(error).__name__}"

    try:
        popup_title = await get_popup_title(client)
    except Exception as error:
        popup_title = f"error:{type(error).__name__}"
    try:
        zone_name = await client.zone_name()
    except Exception as error:
        zone_name = f"error:{type(error).__name__}"

    visible_ui_paths = await _collect_visible_ui_paths(client.root_window)
    blocking_modal_paths = [
        path for path in visible_ui_paths
        if any(token in path.casefold() for token in ("modal", "messagebox", "dialog", "settingpage"))
    ]

    return {
        "zone": zone_name,
        "popup_title": popup_title,
        "phase": getattr(client, "auto_pet_phase", None),
        "cycle": getattr(client, "auto_pet_cycle", 0),
        "focus": await _window_focus_state(client),
        "known_paths": visible,
        "play_control": await _control_state(client, play_dance_game_button_path),
        "cancel_control": await _control_state(client, pet_feed_window_cancel_button_path),
        "level_controls": [
            await _control_state(client, path) for path in dance_game_level_paths
        ],
        "blocking_modal_paths": blocking_modal_paths,
        "play_prompt_text_matches": await _collect_visible_ui_text_matches(client.root_window),
        "visible_ui_paths": visible_ui_paths,
    }


async def _log_pet_ui_timeout(client: Client, stage: str):
    try:
        state = await _pet_ui_debug_state(client)
    except Exception:
        logger.exception(f"Auto Pet - Client {client.title}: Failed to collect UI state for {stage} timeout.")
        return
    phase_started = getattr(client, "auto_pet_phase_started_at", None)
    phase_age = None
    if phase_started:
        phase_age = round(asyncio.get_running_loop().time() - phase_started, 2)
    logger.error(
        f"Auto Pet - Client {client.title}: {stage} timed out; "
        f"last_phase={getattr(client, 'auto_pet_phase', None)!r}, phase_age_seconds={phase_age}, "
        f"cycle={getattr(client, 'auto_pet_cycle', 0)}, identity={_client_identity(client)}, "
        f"ui_state={state}"
    )


async def _wait_for_visible_path(client: Client, path, timeout: float, stage: str):
    deadline = asyncio.get_running_loop().time() + timeout
    while asyncio.get_running_loop().time() < deadline:
        if await is_visible_by_path(client, path):
            return True
        await asyncio.sleep(0.1)
    await _log_pet_ui_timeout(client, stage)
    raise TimeoutError(f"Auto Pet timed out waiting for {stage}")


async def _wait_for_hidden_path(client: Client, path, timeout: float, stage: str):
    deadline = asyncio.get_running_loop().time() + timeout
    while asyncio.get_running_loop().time() < deadline:
        if not await is_visible_by_path(client, path):
            return True
        await asyncio.sleep(0.1)
    await _log_pet_ui_timeout(client, stage)
    raise TimeoutError(f"Auto Pet timed out waiting for {stage} to close")


async def _click_until_hidden(client: Client, path, timeout: float, stage: str):
    deadline = asyncio.get_running_loop().time() + timeout
    attempts = 0
    while asyncio.get_running_loop().time() < deadline:
        if not await is_visible_by_path(client, path):
            logger.info(
                f"Auto Pet - Client {client.title}: {stage} closed after {attempts} click attempt(s)."
            )
            return True
        attempts += 1
        logger.debug(
            f"Auto Pet - Client {client.title}: Clicking {stage}; attempt={attempts}, "
            f"window_handle={getattr(client, 'window_handle', None)}."
        )
        await click_window_by_path(client, path)
        await asyncio.sleep(0.2)
    await _log_pet_ui_timeout(client, stage)
    raise TimeoutError(f"Auto Pet timed out closing {stage}")


async def _close_dance_selection_gracefully(client: Client, cycle_number: int):
    methods = ["ui-path", "rectangle-post", "focus-rectangle"]
    for attempt, method in enumerate(methods, start=1):
        if not await is_visible_by_path(client, pet_feed_window_visible_path):
            logger.info(
                f"Auto Pet - Client {client.title}: Dance Game selection closed before recovery "
                f"attempt={attempt}."
            )
            return True
        cancel_state = await _control_state(client, pet_feed_window_cancel_button_path)
        logger.info(
            f"Auto Pet - Client {client.title}: Cycle {cycle_number} Cancel recovery attempt={attempt}, "
            f"method={method}, cancel_state={cancel_state}."
        )
        try:
            click_sent = await _click_control(
                client,
                pet_feed_window_cancel_button_path,
                method,
                "Dance Game selection Cancel button",
            )
        except Exception:
            click_sent = False
            logger.exception(
                f"Auto Pet - Client {client.title}: Cancel click method {method!r} failed; "
                "continuing bounded close recovery."
            )
        closed = bool(
            click_sent
            and await _wait_for_hidden_path_no_error(
                client,
                pet_feed_window_visible_path,
                timeout=1.5,
            )
        )
        logger.info(
            f"Auto Pet - Client {client.title}: Cancel click result; attempt={attempt}, method={method}, "
            f"click_sent={click_sent}, selection_closed={closed}."
        )
        if closed:
            return True

    state_before_escape = await _pet_ui_debug_state(client)
    selection_active = await is_visible_by_path(client, pet_feed_window_visible_path)
    cancel_state = state_before_escape["cancel_control"]
    blocking_modals = state_before_escape["blocking_modal_paths"]
    escape_key = _find_supported_keycode("ESC", "ESCAPE")
    escape_supported = escape_key is not None
    escape_safe = bool(
        selection_active
        and cancel_state["visible"]
        and not blocking_modals
        and escape_supported
    )
    logger.warning(
        f"Auto Pet - Client {client.title}: Cancel methods exhausted; "
        f"escape_supported={escape_supported}, escape_key="
        f"{getattr(escape_key, 'name', None)!r}, escape_safe={escape_safe}, "
        f"escape_blocked_to_avoid_settings={not escape_safe}, popup_title="
        f"{state_before_escape['popup_title']!r}, blocking_modals={blocking_modals}."
    )
    if escape_safe:
        escape_sent = await _send_supported_key(
            client,
            ("ESC", "ESCAPE"),
            "Dance Game selection Escape close fallback",
        )
        closed = await _wait_for_hidden_path_no_error(
            client,
            pet_feed_window_visible_path,
            timeout=1.5,
        ) if escape_sent else False
        settings_opened = await is_visible_by_path(client, game_settings_page_path)
        logger.info(
            f"Auto Pet - Client {client.title}: Escape fallback used={escape_sent}, "
            f"selection_closed={closed}, settings_opened={settings_opened}."
        )
        if settings_opened:
            logger.error(
                f"Auto Pet - Client {client.title}: Escape opened game settings unexpectedly; "
                "closing settings once through the known UI path."
            )
            await click_window_by_path(client, close_spellbook_path)
        if closed:
            return True
    elif not escape_supported:
        logger.warning(
            f"Auto Pet - Client {client.title}: Escape fallback skipped because neither "
            "Keycode.ESC nor Keycode.ESCAPE is supported; continuing graceful per-client stop."
        )

    await _log_pet_ui_timeout(client, "Dance Game selection stuck/inert close recovery")
    logger.error(
        f"Auto Pet - Client {client.title}: Dance Game selection UI stuck/inert; could not start or close. "
        "Stopping only this client's Auto Pet worker without raising TimeoutError."
    )
    return False


async def _wait_for_hidden_path_no_error(client: Client, path, timeout: float):
    deadline = asyncio.get_running_loop().time() + timeout
    while asyncio.get_running_loop().time() < deadline:
        try:
            if not await is_visible_by_path(client, path):
                return True
        except Exception:
            logger.exception(
                f"Auto Pet - Client {client.title}: UI visibility read failed during graceful close; "
                "continuing bounded recovery."
            )
        await asyncio.sleep(0.1)
    try:
        return not await is_visible_by_path(client, path)
    except Exception:
        return False


async def _post_finish_ui_state(client: Client):
    paths = {
        "reward_visible": won_pet_game_rewards_window_path,
        "finish_visible": won_finish_pet_button,
        "dance_action_visible": dance_game_action_textbox_path,
        "pet_level_up_visible": won_pet_leveled_up_window_path,
        "selection_visible": pet_feed_window_visible_path,
    }
    state = {}
    for name, path in paths.items():
        try:
            state[name] = await is_visible_by_path(client, path)
        except Exception as error:
            state[name] = f"error:{type(error).__name__}"
    try:
        state["popup_title"] = await get_popup_title(client)
    except Exception as error:
        state["popup_title"] = f"error:{type(error).__name__}"
    state["pet_stat_animation_detected"] = None
    state["pet_stat_animation_note"] = "no reliable pet-stat animation path is exposed"
    return state


async def _wait_for_post_finish_stability(client: Client, cycle_number: int):
    _set_auto_pet_phase(
        client,
        "post-finish-stabilizing",
        cycle_number,
        {
            "cooldown_seconds": _AUTO_PET_POST_FINISH_COOLDOWN_SECONDS,
            "timeout_seconds": _AUTO_PET_POST_FINISH_TIMEOUT_SECONDS,
        },
    )
    initial_state = await _post_finish_ui_state(client)
    logger.info(
        f"Auto Pet - Client {client.title}: Cycle {cycle_number} post-Finish stabilization "
        f"started; ui_state={initial_state}."
    )

    loop = asyncio.get_running_loop()
    started_at = loop.time()
    cooldown_ends_at = started_at + _AUTO_PET_POST_FINISH_COOLDOWN_SECONDS
    deadline = started_at + _AUTO_PET_POST_FINISH_TIMEOUT_SECONDS
    stable_reads = 0
    last_state = initial_state
    while loop.time() < deadline:
        last_state = await _post_finish_ui_state(client)
        reset_ready = all(
            last_state[name] is False
            for name in (
                "reward_visible",
                "finish_visible",
                "dance_action_visible",
                "pet_level_up_visible",
            )
        )
        if loop.time() >= cooldown_ends_at and reset_ready:
            stable_reads += 1
            if stable_reads >= 3:
                logger.info(
                    f"Auto Pet - Client {client.title}: Cycle {cycle_number} post-Finish "
                    f"stabilization complete; reward_window_closed=True, ui_state={last_state}."
                )
                return True
        else:
            stable_reads = 0
        await asyncio.sleep(0.15)

    logger.warning(
        f"Auto Pet - Client {client.title}: Cycle {cycle_number} post-Finish stabilization "
        f"timed out; reward_window_closed={last_state.get('reward_visible') is False}, "
        f"last_ui_state={last_state}."
    )
    return False


async def _open_dance_selection(client: Client, cycle_number: int, fresh_open: bool):
    _set_auto_pet_phase(
        client,
        "opening-dance-selection",
        cycle_number,
        {"fresh_open_requested": fresh_open},
    )
    if await is_visible_by_path(client, pet_feed_window_visible_path):
        logger.info(
            f"Auto Pet - Client {client.title}: Cycle {cycle_number} Dance Game selection already "
            f"visible; selection_session={'reused' if fresh_open else 'initial-existing'}."
        )
        return True

    await _wait_for_popup_title(
        client,
        "Dance Game",
        _AUTO_PET_ENTRY_TIMEOUT,
        "Dance Game sigil popup",
    )
    deadline = asyncio.get_running_loop().time() + _AUTO_PET_FEEDER_TIMEOUT
    attempts = 0
    while asyncio.get_running_loop().time() < deadline:
        if await is_visible_by_path(client, pet_feed_window_visible_path):
            logger.info(
                f"Auto Pet - Client {client.title}: Cycle {cycle_number} fresh Dance Game selection "
                f"opened after X attempts={attempts}; identity={_client_identity(client)}."
            )
            return True
        attempts += 1
        sent = await _send_supported_key(
            client,
            ("X",),
            f"Cycle {cycle_number} open Dance Game selection",
        )
        logger.info(
            f"Auto Pet - Client {client.title}: Cycle {cycle_number} selection reopen X result; "
            f"attempt={attempts}, sent={sent}, input_backend='client.send_key (same as bot sendkey)'."
        )
        await asyncio.sleep(0.35)

    await _log_pet_ui_timeout(client, "fresh Dance Game selection opening")
    return False


async def _refresh_dance_selection(
    client: Client,
    cycle_number: int,
    reason: str,
    reopen: bool,
):
    _set_auto_pet_phase(
        client,
        "refreshing-dance-selection",
        cycle_number,
        {"reason": reason, "reopen": reopen},
    )
    before_state = await _post_finish_ui_state(client)
    logger.info(
        f"Auto Pet - Client {client.title}: Cycle {cycle_number} fresh selection reset started; "
        f"reason={reason!r}, reopen={reopen}, state_before={before_state}."
    )
    try:
        closed = await _close_dance_selection_gracefully(client, cycle_number)
    except Exception:
        logger.exception(
            f"Auto Pet - Client {client.title}: Cycle {cycle_number} fresh selection close failed; "
            "converting to a bounded per-client recovery failure."
        )
        return False
    if not closed:
        logger.error(
            f"Auto Pet - Client {client.title}: Cycle {cycle_number} fresh selection reset could "
            "not close the old selection session."
        )
        return False
    if not await _wait_for_hidden_path_no_error(
        client,
        pet_feed_window_visible_path,
        timeout=2.0,
    ):
        logger.error(
            f"Auto Pet - Client {client.title}: Cycle {cycle_number} old selection session did not "
            "remain hidden after close."
        )
        return False

    await asyncio.sleep(0.75)
    if not reopen:
        logger.info(
            f"Auto Pet - Client {client.title}: Cycle {cycle_number} old selection session closed; "
            "the next cycle will open a fresh session."
        )
        return True

    opened = await _open_dance_selection(client, cycle_number, fresh_open=True)
    after_state = await _post_finish_ui_state(client)
    logger.info(
        f"Auto Pet - Client {client.title}: Cycle {cycle_number} fresh selection reopen finished; "
        f"opened={opened}, state_after={after_state}."
    )
    return opened


async def _find_dance_action_window(client: Client):
    action_window = await get_window_from_path(client.root_window, dance_game_action_textbox_path)
    if action_window and await action_window.is_visible():
        return action_window

    for candidate in await client.root_window.get_windows_with_name("txtAction"):
        if await candidate.is_visible():
            return candidate
    return None


async def _wait_for_dance_action_window(client: Client, timeout: float):
    logger.debug(f"Auto Pet - Client {client.title}: Waiting for Dance Game screen.")
    deadline = asyncio.get_running_loop().time() + timeout
    while asyncio.get_running_loop().time() < deadline:
        action_window = await _find_dance_action_window(client)
        if action_window is not None:
            logger.info(f"Auto Pet - Client {client.title}: Dance Game screen detected.")
            return action_window
        await asyncio.sleep(0.1)
    await _log_pet_ui_timeout(client, "Dance Game screen")
    raise TimeoutError("Auto Pet timed out waiting for the Dance Game screen")


async def _wait_for_action_text(action_window, predicate, timeout: float, stage: str):
    deadline = asyncio.get_running_loop().time() + timeout
    last_text = None
    while asyncio.get_running_loop().time() < deadline:
        last_text = await action_window.maybe_text()
        if predicate(last_text):
            return last_text
        await asyncio.sleep(0.125)
    raise TimeoutError(f"Auto Pet timed out during {stage}; last_action_text={last_text!r}")


async def _read_dance_moves(client: Client, round_number: int, timeout: float = 6.0):
    deadline = asyncio.get_running_loop().time() + timeout
    last_error = None
    while asyncio.get_running_loop().time() < deadline:
        try:
            moves = await client.hook_handler.read_current_dance_game_moves()
            if moves:
                return moves
        except (HookNotActive, HookNotReady, MemoryReadError) as error:
            last_error = error
        await asyncio.sleep(0.1)
    raise RuntimeError(
        f"Dance move hook was not ready for round {round_number}; last_error={last_error}"
    )

async def navigate_to_pavilion_from_commons(cl: Client):
    # Teleport to pet pavilion door
    pavilion_XYZ = XYZ(8426.3779296875, -2165.6982421875, -27.913818359375)
    await navmap_tp(cl, pavilion_XYZ)
    await cl.wait_for_zone_change(name='WizardCity/WC_Hub')
    await asyncio.sleep(2.0)


async def navigate_to_dance_game(cl: Client):
    # Walk forward, to Milo Barker
    await cl.goto(x=-1738.7811279296875, y=-387.345458984375)
    # Walk in front of pet game
    await cl.goto(x=-4090.10888671875, y=-1186.3660888671875)
    # Walk onto sigil
    await cl.goto(x=-4449.36669921875, y=-992.9967651367188)


async def nomnom(client: Client, ignore_pet_level_up: bool, only_play_dance_game: bool):
    mode = "normal-play" if only_play_dance_game else "skip"
    completed = False
    client.auto_pet_stop_reason = None
    _set_auto_pet_phase(client, "task-started", detail={"mode": mode})
    try:
        stop_reason = await _nomnom(client, ignore_pet_level_up, only_play_dance_game)
        completed = True
        return stop_reason
    except CancelledError:
        logger.warning(
            f"Auto Pet - Client {client.title}: Task cancelled; the Auto Pet hotkey, "
            "client lifecycle, or task restart stopped the run."
        )
        raise
    except Exception:
        logger.exception(f"Auto Pet - Client {client.title}: Task failed before snack feeding completed.")
        raise
    finally:
        if client.dance_hook_status:
            await attempt_deactivate_dance_hook(client)
        client.feeding_pet_status = False
        result = (
            "graceful-stop"
            if completed and getattr(client, "auto_pet_stop_reason", None)
            else "success"
            if completed
            else "failed-or-cancelled"
        )
        _set_auto_pet_phase(
            client,
            "task-finished",
            getattr(client, "auto_pet_cycle", 0),
            {"result": result, "stop_reason": getattr(client, "auto_pet_stop_reason", None)},
        )


async def _nomnom(client: Client, ignore_pet_level_up: bool, only_play_dance_game: bool):
    finished_feeding = False
    dance_hook_activated = False
    selection_close_failed = False
    cycle_number = 0

    while not finished_feeding:
        _set_auto_pet_phase(client, "waiting-for-dance-popup", cycle_number)
        selection_opened = await _open_dance_selection(
            client,
            cycle_number,
            fresh_open=cycle_number > 0,
        )
        if not selection_opened:
            client.auto_pet_stop_reason = "Dance Game selection could not be opened fresh"
            finished_feeding = True
            continue

        client.feeding_pet_status = True
        # click until feeder opens
        # while await client.is_in_npc_range():
        #     await client.send_key(Keycode.X, 0.1)
        #     await asyncio.sleep(.2)

        # wait for pet window to open
        # while not await is_visible_by_path(client, pet_feed_window_visible_path):
        #     await asyncio.sleep(.1)

        energy_cost_txt = await get_window_from_path(client.root_window, pet_feed_window_energy_cost_textbox_path)
        total_energy_txt = await get_window_from_path(client.root_window, pet_feed_window_your_energy_textbox_path)

        energy_cost = await energy_cost_txt.maybe_text()
        total_energy = await total_energy_txt.maybe_text()

        energy_cost = energy_cost[8:]
        total_energy = total_energy[8:]
        total_energy = total_energy.split('/', 1)[0]
        energy_cost = int(energy_cost)
        total_energy = int(total_energy)

        # if player has enough energy to play the game
        if total_energy >= energy_cost:
            _set_auto_pet_phase(
                client,
                "energy-confirmed",
                cycle_number,
                {"energy": total_energy, "cost": energy_cost},
            )
            # Activate the dance hook whenever normal play is selected or skipping is unavailable.
            if (only_play_dance_game or not await is_visible_by_path(client, skip_pet_game_button_path)) and not dance_hook_activated:
                _set_auto_pet_phase(client, "activating-dance-hook", cycle_number)
                # dance hook seems to need time to activate fully - without a sleep, it will miss turns in the game
                dance_hook_activated = await attempt_activate_dance_hook(client, sleep_time=5.0)
                if not dance_hook_activated:
                    raise RuntimeError("Dance game hook activation failed; refusing to start an unsolved pet game")


            # skip game if it is an option and the user's config for always playing the game is off
            if await is_visible_by_path(client, skip_pet_game_button_path) and not only_play_dance_game:
                logger.warning(
                    'Auto Pet - Client ' + client.title +
                    ': Skip Pet Games is enabled; using SkipGameButton instead of Play.'
                )
                # click skip game button until window changes
                while await is_visible_by_path(client, pet_feed_window_visible_path):
                    if await is_visible_by_path(client, skip_pet_game_button_path):
                        logger.debug(
                            'Auto Pet - Client ' + client.title +
                            ': Clicking Skip Game via UI path ' + str(skip_pet_game_button_path)
                        )
                        async with client.mouse_handler:
                            await click_window_by_path(client, skip_pet_game_button_path)
                        await asyncio.sleep(.2)

                # wait for reward window to show up
                while not await is_visible_by_path(client, skipped_pet_game_rewards_window_path):
                    await asyncio.sleep(.1)

                # click 'Next' button
                if await is_visible_by_path(client, skipped_pet_game_continue_and_feed_button_path):
                    async with client.mouse_handler:
                        await click_window_by_path(client, skipped_pet_game_continue_and_feed_button_path)
                    await asyncio.sleep(1.5)

                # click first snack
                if await is_visible_by_path(client, skipped_first_pet_snack_path):
                    async with client.mouse_handler:
                        await click_window_by_path(client, skipped_first_pet_snack_path)
                    await asyncio.sleep(.6)

                    # Click 'Feed Pet'
                    if await is_visible_by_path(client, skipped_pet_game_continue_and_feed_button_path):
                        async with client.mouse_handler:
                            await click_window_by_path(client, skipped_pet_game_continue_and_feed_button_path)
                        await asyncio.sleep(1.0)

                        # Handle what happens when the pet levels up
                        # if user has ignore_pet_level_up = True, exit out of the level up screen and continue questing
                        # otherwise, leave it up and force user to close it themselves
                        if await is_visible_by_path(client, skipped_pet_leveled_up_window_path):
                            if not ignore_pet_level_up:
                                logger.info('Auto Pet - Client ' + client.title + '\'s pet leveled uclient.  Please close the window to continue, or exit Deimos if you wish to stop questing.')
                                logger.info('These pauses can be disabled in the config file by setting ignore_pet_level_up = True')

                                # wait for the user to realize their pet leveled up and wait for them to manually close the window
                                while await is_visible_by_path(client, skipped_pet_leveled_up_window_path):
                                    await asyncio.sleep(1.0)
                            else:
                                # while pet leveled up window is open, continually click exit button
                                while await is_visible_by_path(client, skipped_pet_leveled_up_window_path):
                                    if await is_visible_by_path(client, exit_skipped_pet_leveled_up_path):
                                        async with client.mouse_handler:
                                            await click_window_by_path(client, exit_skipped_pet_leveled_up_path)
                                        await asyncio.sleep(.2)

                        # wait for final screen
                        while not await is_visible_by_path(client, skipped_finish_pet_button):
                            await asyncio.sleep(.1)

                        # click 'Finish' button to exit all the way out
                        while await is_visible_by_path(client, skipped_finish_pet_button):
                            async with client.mouse_handler:
                                await click_window_by_path(client, skipped_finish_pet_button)
                            await asyncio.sleep(.2)

                        # wait for reward screen to close
                        while await is_visible_by_path(client, skipped_pet_game_rewards_window_path):
                            await asyncio.sleep(.1)
                else:
                    logger.info('Auto Pet - Client ' + client.title + ' is out of snacks.')
                    client.auto_pet_stop_reason = "No snacks available"
                    finished_feeding = True

                await asyncio.sleep(.5)
            # Play the Dance Game normally unless skipping was explicitly enabled.
            # thanks to Peechez for the actual dance game playing code
            else:
                cycle_number += 1
                _set_auto_pet_phase(
                    client,
                    "selecting-track-level-and-play",
                    cycle_number,
                    {"skip_game": False},
                )
                if not await _start_dance_game_cycle(client, cycle_number):
                    client.auto_pet_stop_reason = (
                        client.auto_pet_stop_reason
                        or "Dance Game selection UI stuck/inert; could not start"
                    )
                    finished_feeding = True
                    continue

                _set_auto_pet_phase(client, "waiting-for-dance-screen", cycle_number)

                # automatic success method
                # play the dance game and win it
                await dancedance(client)

                # if we leveled up from the small amount of XP the pet game gave us, account for it
                if await is_visible_by_path(client, won_pet_leveled_up_window_path):
                    logger.info(f"Auto Pet - Client {client.title}: Handling pet level-up before snack selection.")
                    await won_game_leveled_up(client, ignore_pet_level_up)

                _set_auto_pet_phase(client, "waiting-for-reward", cycle_number)
                await _wait_for_visible_path(
                    client,
                    won_pet_game_rewards_window_path,
                    _PET_REWARD_TIMEOUT,
                    "pet reward screen",
                )
                await _wait_for_visible_path(
                    client,
                    won_pet_game_continue_and_feed_button_path,
                    10.0,
                    "reward Continue button",
                )
                _set_auto_pet_phase(client, "opening-snack-list", cycle_number)
                await click_window_by_path(client, won_pet_game_continue_and_feed_button_path)
                await asyncio.sleep(1.0)

                try:
                    await _wait_for_visible_path(
                        client,
                        won_first_pet_snack_path,
                        12.0,
                        "snack list",
                    )
                except TimeoutError:
                    logger.error(
                        f"Auto Pet - Client {client.title}: Snack feeding was not reached because "
                        "snack index 0 never appeared; treating this as out of snacks."
                    )
                    client.auto_pet_stop_reason = "No snack appeared"
                    finished_feeding = True
                    continue

                snack_window = await get_window_from_path(client.root_window, won_first_pet_snack_path)
                try:
                    snack_name = await snack_window.maybe_text()
                except Exception:
                    snack_name = None
                logger.info(
                    f"Auto Pet - Client {client.title}: Snack list detected; selecting "
                    f"snack index=0, name={snack_name!r}."
                )
                _set_auto_pet_phase(
                    client,
                    "selecting-snack",
                    cycle_number,
                    {"snack_index": 0, "snack_name": snack_name},
                )
                await click_window_by_path(client, won_first_pet_snack_path)
                await asyncio.sleep(.6)

                await _wait_for_visible_path(
                    client,
                    won_pet_game_continue_and_feed_button_path,
                    10.0,
                    "Feed Pet button",
                )
                _set_auto_pet_phase(client, "feeding-snack", cycle_number, {"snack_index": 0})
                await won_game_leveled_up(client, ignore_pet_level_up)
                logger.info(f"Auto Pet - Client {client.title}: Snack fed successfully.")

                await _wait_for_visible_path(
                    client,
                    won_finish_pet_button,
                    _PET_REWARD_TIMEOUT,
                    "pet reward Finish button",
                )
                _set_auto_pet_phase(client, "clicking-finish", cycle_number)
                await _click_until_hidden(
                    client,
                    won_finish_pet_button,
                    10.0,
                    "pet reward Finish button",
                )
                await _wait_for_hidden_path(
                    client,
                    won_pet_game_rewards_window_path,
                    10.0,
                    "pet reward screen",
                )
                reward_closed = not await is_visible_by_path(
                    client,
                    won_pet_game_rewards_window_path,
                )
                logger.info(
                    f"Auto Pet - Client {client.title}: Cycle {cycle_number} post-Finish reward "
                    f"window closed={reward_closed}."
                )
                stabilized = await _wait_for_post_finish_stability(client, cycle_number)
                if not stabilized:
                    client.auto_pet_stop_reason = (
                        "Pet game UI did not stabilize after Finish"
                    )
                    finished_feeding = True
                    continue
                reset = await _refresh_dance_selection(
                    client,
                    cycle_number,
                    reason="completed cycle requires a fresh selection session",
                    reopen=False,
                )
                if not reset:
                    client.auto_pet_stop_reason = (
                        "Dance Game selection UI stuck/inert after Finish; could not reset"
                    )
                    finished_feeding = True
                    continue
                logger.info(
                    f"Auto Pet - Client {client.title}: Pet game cycle complete; "
                    "old selection session closed and continuing with a fresh session."
                )
                _set_auto_pet_phase(client, "cycle-complete", cycle_number)

                await asyncio.sleep(.25)
        else:
            logger.info('Auto Pet - Client ' + client.title + ' is out of energy.')
            client.auto_pet_stop_reason = (
                f"Insufficient pet energy: available={total_energy}, required={energy_cost}"
            )
            finished_feeding = True

    # feed window may still be open, close it
    if await is_visible_by_path(client, pet_feed_window_visible_path):
        _set_auto_pet_phase(client, "closing-dance-selection", cycle_number)
        try:
            selection_closed = await _close_dance_selection_gracefully(client, cycle_number)
        except Exception:
            selection_closed = False
            logger.exception(
                f"Auto Pet - Client {client.title}: Dance Game close recovery encountered an error; "
                "converting it to a graceful per-client stop."
            )
        if not selection_closed:
            selection_close_failed = True
            client.auto_pet_stop_reason = (
                "Dance Game selection UI stuck/inert; could not start or close"
            )
            _set_auto_pet_phase(
                client,
                "dance-selection-stuck",
                cycle_number,
                {"stop_reason": client.auto_pet_stop_reason},
            )

    if dance_hook_activated:
        logger.debug('Client ' + client.title + ': Deactivating dance game hook.')
        await attempt_deactivate_dance_hook(client)

    # home button can in rare cases be greyed out after auto_buy - wait some time to make sure that clients don't get stuck if other code tries to send them home
    # await asyncio.sleep(6.5)

    client.feeding_pet_status = False

    if selection_close_failed:
        logger.error(
            f"Auto Pet - Client {client.title}: Graceful per-client stop complete; "
            f"reason={client.auto_pet_stop_reason!r}, dance_hook_deactivated="
            f"{not client.dance_hook_status}, identity={_client_identity(client)}."
        )
        return client.auto_pet_stop_reason

    # wait for client or code to walk off the sigil
    popup_deadline = asyncio.get_running_loop().time() + 10.0
    while await get_popup_title(client) == 'Dance Game':
        if asyncio.get_running_loop().time() >= popup_deadline:
            await _log_pet_ui_timeout(client, "final Dance Game popup close")
            raise TimeoutError(
                f"Auto Pet - Client {client.title}: final Dance Game popup did not close"
            )
        await asyncio.sleep(.125)
    return client.auto_pet_stop_reason or "Completed all available pet-game cycles"


# Thanks to Peechez for this code from wizdancer
async def dancedance(client: Client):
    _set_auto_pet_phase(client, "waiting-for-dance-action-window", getattr(client, "auto_pet_cycle", 0))
    action_window = await _wait_for_dance_action_window(client, _DANCE_SCREEN_TIMEOUT)
    _set_auto_pet_phase(client, "dance-screen-detected", getattr(client, "auto_pet_cycle", 0))

    for round_number in range(1, 6):
        _set_auto_pet_phase(
            client,
            f"dance-round-{round_number}",
            getattr(client, "auto_pet_cycle", 0),
        )
        logger.info(f"Auto Pet - Client {client.title}: Dance round {round_number}/5 started.")
        try:
            sequence_text = await _wait_for_action_text(
                action_window,
                lambda text: text != "<center>Go!",
                _DANCE_ROUND_TIMEOUT,
                f"round {round_number} sequence display",
            )
            logger.debug(
                f"Auto Pet - Client {client.title}: Round {round_number} sequence display detected; "
                f"action_text={sequence_text!r}."
            )
            await _wait_for_action_text(
                action_window,
                lambda text: text == "<center>Go!",
                _DANCE_ROUND_TIMEOUT,
                f"round {round_number} Go prompt",
            )
        except TimeoutError:
            await _log_pet_ui_timeout(client, f"Dance round {round_number}")
            logger.error(f"Auto Pet - Client {client.title}: Dance round {round_number} failed to advance.")
            raise

        await asyncio.sleep(1.5)
        moves = await _read_dance_moves(client, round_number)
        logger.info(
            f"Auto Pet - Client {client.title}: Round {round_number} detected arrow sequence={moves!r}."
        )
        logger.debug(
            f"Auto Pet - Client {client.title}: Round {round_number} sending arrow key presses={list(moves)}."
        )
        window_handle = getattr(client, "window_handle", None)
        if not window_handle:
            raise RuntimeError(
                f"Auto Pet - Client {client.title}: cannot send dance arrows without a window handle"
            )
        logger.info(
            f"Auto Pet - Client {client.title}: Sending round {round_number} arrows directly to "
            f"window_handle={window_handle}, process_id={getattr(client, 'process_id', None)}."
        )
        await post_keys(client, moves)
        logger.info(f"Auto Pet - Client {client.title}: Round {round_number} arrow presses sent.")

        await asyncio.sleep(0.5)
        try:
            result_text = await action_window.maybe_text()
        except Exception:
            result_text = "<action window transitioned>"
        lowered_result = (result_text or "").lower()
        if any(word in lowered_result for word in ("fail", "wrong", "miss")):
            outcome = "failure"
        elif any(word in lowered_result for word in ("great", "good", "perfect", "success")):
            outcome = "success"
        else:
            outcome = "submitted"
        logger.info(
            f"Auto Pet - Client {client.title}: Round {round_number} outcome={outcome}; "
            f"action_text={result_text!r}."
        )

    logger.info(f"Auto Pet - Client {client.title}: All dance rounds submitted; waiting for results.")
    deadline = asyncio.get_running_loop().time() + _PET_REWARD_TIMEOUT
    while asyncio.get_running_loop().time() < deadline:
        if await is_visible_by_path(client, won_pet_game_rewards_window_path):
            logger.info(f"Auto Pet - Client {client.title}: Dance game complete; reward screen detected.")
            return
        if await is_visible_by_path(client, won_pet_leveled_up_window_path):
            logger.info(f"Auto Pet - Client {client.title}: Dance game complete; pet level-up screen detected.")
            return
        await asyncio.sleep(0.1)

    await _log_pet_ui_timeout(client, "Dance Game results")
    raise TimeoutError("Auto Pet timed out waiting for Dance Game results")


async def won_game_leveled_up(client: Client, auto_pet_ignore_pet_level_up):
    await click_window_by_path(client, won_pet_game_continue_and_feed_button_path)
    await asyncio.sleep(1.0)
    if await is_visible_by_path(client, won_pet_leveled_up_window_path):
        if not auto_pet_ignore_pet_level_up:
            logger.info('Auto Pet - Client ' + client.title + '\'s pet leveled up.  Please close the window to continue, or exit Deimos if you wish to stop questing.')
            logger.info('These pauses can be disabled in the config file by setting auto_pet_ignore_pet_level_up = True')

            # wait for the user to realize their pet leveled up and wait for them to manually close the window
            while await is_visible_by_path(client, won_pet_leveled_up_window_path):
                await asyncio.sleep(1.0)
        else:
            # while pet leveled up window is open, continually click exit button
            while await is_visible_by_path(client, won_pet_leveled_up_window_path):
                if await is_visible_by_path(client, exit_won_pet_leveled_up_path):
                    await click_window_by_path(client, exit_won_pet_leveled_up_path)
                    await asyncio.sleep(.2)


async def auto_pet(client: Client, ignore_pet_level_up: bool, only_play_dance_game: bool, questing: bool = False):
    # we know we are on the pet sigil or going to it, activate and let nomnom deactivate when it is finished
    client.feeding_pet_status = True

    started_at_pavilion = False
    if await client.zone_name() != 'WizardCity/WC_Streets/Interiors/WC_PET_Park':
        original_mana = await client.stats.current_mana()
        while await client.stats.current_mana() >= original_mana:
            logger.debug(f'Client {client.title} - Marking Location')
            await client.send_key(Keycode.PAGE_DOWN, 0.1)
            await asyncio.sleep(.75)

        await asyncio.sleep(.5)
        # Navigate to ravenwood
        await navigate_to_ravenwood(client)
        # Navigate to commons from ravenwood
        await navigate_to_commons_from_ravenwood(client)
        # Navigate to pet pavilion from commons
        await navigate_to_pavilion_from_commons(client)
        # Navigate to sigil
        await navigate_to_dance_game(client)
    else:
        started_at_pavilion = True
        try:
            await client.teleport(XYZ(x=-4450.57958984375, y=-994.8973388671875, z=-8.041412353515625))
        except ValueError:
            await asyncio.sleep(3.0)
            await client.teleport(XYZ(x=-4450.57958984375, y=-994.8973388671875, z=-8.041412353515625))


        # for i in range(3):
        #     await client.send_key(Keycode.END, 0.1)
        #
        # try:
        #     await safe_wait_for_zone_change(client, name='WizardCity/WC_Streets/Interiors/WC_PET_Park')
        # # commons button was probably on cooldown.  wait and try again
        # except LoadingScreenNotFound:
        #     logger.debug('Failed to return to commons - sleeping and trying again.')
        #     await asyncio.sleep(30.0)
        #     for i in range(3):
        #         await client.send_key(Keycode.END, 0.1)
        #
        #     await client.wait_for_zone_change(name='WizardCity/WC_Streets/Interiors/WC_PET_Park')
        #
        # await asyncio.sleep(2.0)
        # # Navigate to pet pavilion from commons
        # await navigate_to_pavilion_from_commons(client)
        # # Navigate to sigil
        # await navigate_to_dance_game(client)

    # lets outer functions know when the client has leveled up and has more energy to use
    if questing:
        client.character_level = await client.stats.reference_level()

    # feed the pet
    # await nomnom(client, ignore_pet_level_up, only_play_dance_game)

    while client.feeding_pet_status:
        await asyncio.sleep(.1)

    await asyncio.sleep(1.0)

    # walk off of the sigil to stop auto pet from triggering
    # await client.goto(-3830.433837890625, -1301.0308837890625)

    if not started_at_pavilion:
        # return to last location
        await client.send_key(Keycode.PAGE_UP, 0.1)

        # account for teleporting to mark
        # if any error occurs, just let auto quest take care of it
        while True:
            try:
                await safe_wait_for_zone_change(client, name='WizardCity/WC_Streets/Interiors/WC_PET_Park', handle_hooks_if_needed=True)
                break
            # something may have gone wrong initially with the teleport mark - we never entered a loading screen
            except LoadingScreenNotFound:
                logger.debug('Client ' + client.title + 'failed to recall from pet pavilion.')
                pass
            # we attempted to teleport to a closed dungeon
            except FriendBusyOrInstanceClosed:
                logger.debug('Client ' + client.title + 'failed to recall from pet pavilion - instance was closed.')
                break

