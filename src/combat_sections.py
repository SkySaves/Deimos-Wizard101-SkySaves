import re


PLAYER_SECTION = re.compile(r'###\s*p\s*(\d+)')


def scan_combat_configs(
    source: str, fallback_clients: int = 1, line_separator: str = "\n"
) -> tuple[dict[int, str], dict[int, int]]:
    lines = source.split(line_separator)
    configs = {}
    first_lines = {}
    player_index = -1
    section_start = 0

    for index, line in enumerate(lines):
        header = PLAYER_SECTION.search(line)
        if header is None:
            continue
        if player_index != -1:
            configs[player_index] = line_separator.join(lines[section_start:index])
            first_lines[player_index] = section_start + 1
        player_index = int(header.group(1)) - 1
        section_start = index + 1

    if player_index == -1:
        return ({index: source for index in range(fallback_clients)},
                dict.fromkeys(range(fallback_clients), 1))

    configs[player_index] = line_separator.join(lines[section_start:])
    first_lines[player_index] = section_start + 1
    return configs, first_lines
