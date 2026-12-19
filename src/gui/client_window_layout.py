from math import ceil, isqrt

import win32api
import win32con
import win32gui
import win32process


def tile_rectangles(
    work_area: tuple[int, int, int, int], count: int
) -> list[tuple[int, int, int, int]]:
    if count <= 0:
        return []
    left, top, right, bottom = work_area
    columns = isqrt(count - 1) + 1
    rows = ceil(count / columns)
    width, height = right - left, bottom - top
    rectangles = []
    for index in range(count):
        row, column = divmod(index, columns)
        x = left + column * width // columns
        y = top + row * height // rows
        rectangles.append((
            x, y,
            left + (column + 1) * width // columns - x,
            top + (row + 1) * height // rows - y,
        ))
    return rectangles


def tile_client_windows(
    handles: list[int], parent_handle: int, original_placements: dict
) -> tuple[int, int]:
    monitor = win32api.MonitorFromWindow(parent_handle, win32con.MONITOR_DEFAULTTONEAREST)
    area = win32api.GetMonitorInfo(monitor)["Work"]
    moved = 0
    for handle, rectangle in zip(handles, tile_rectangles(area, len(handles)), strict=True):
        try:
            _, previous_owner = original_placements.get(handle, (None, None))
            placement = win32gui.GetWindowPlacement(handle)
            owner = win32gui.GetClassName(handle), win32process.GetWindowThreadProcessId(handle)
            if previous_owner != owner:
                original_placements[handle] = (placement, owner)
            if win32gui.IsIconic(handle) or placement[1] == win32con.SW_SHOWMAXIMIZED:
                win32gui.ShowWindow(handle, win32con.SW_SHOWNOACTIVATE)
            win32gui.SetWindowPos(
                handle, 0, *rectangle, win32con.SWP_NOZORDER | win32con.SWP_NOACTIVATE,
            )
        except win32gui.error:
            continue
        moved += 1
    return moved, len(handles) - moved


def restore_client_windows(handles: list[int], original_placements: dict) -> tuple[int, int]:
    restored = failed = 0
    for handle in handles:
        saved = original_placements.get(handle)
        if saved is None:
            continue
        placement, owner = saved
        try:
            if owner != (win32gui.GetClassName(handle), win32process.GetWindowThreadProcessId(handle)):
                original_placements.pop(handle, None)
                failed += 1
                continue
            win32gui.SetWindowPlacement(handle, placement)
        except win32gui.error:
            failed += 1
            continue
        original_placements.pop(handle, None)
        restored += 1
    return restored, failed
