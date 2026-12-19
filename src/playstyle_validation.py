import re

from lark.exceptions import UnexpectedEOF, UnexpectedInput, VisitError

from src.combat_sections import scan_combat_configs
from src.config_combat import StrCombatConfigProvider, parse_combat_profile_options


def _error_location(error, config: str) -> tuple[str, int]:
    original = getattr(error, "orig_exc", error)
    if isinstance(original, UnexpectedEOF):
        return str(original).splitlines()[0], config.count("\n") + 1

    metadata = getattr(getattr(error, "obj", None), "meta", None)
    line = getattr(original, "line", None) or getattr(metadata, "line", None)
    message = str(original).split("\n", 1)[0]
    return re.sub(r',? at line \d+ col(?:umn)? \d+\s*$', '', message), max(1, line or 1)


def prepare_playstyle_application(
    source: str, client_count: int, default_config: str
) -> tuple[list[str], str | None]:
    if not source.strip():
        return [], None

    sections, first_lines = scan_combat_configs(source, max(1, client_count))
    parsed_texts = set()
    source_lines = source.split("\n")
    for index in sorted(sections, key=first_lines.get):
        config = sections[index]
        if config in parsed_texts:
            continue
        profile_name = parse_combat_profile_options(config).get("deimos_profile", "")
        if profile_name and config.strip().casefold() == profile_name.casefold():
            parsed_texts.add(config)
            continue

        line = first_lines[index]
        if not config.strip():
            return [], f"p{index + 1}, line {min(line, len(source_lines))}: Empty playstyle section."
        try:
            parsed = StrCombatConfigProvider(config).config
        except (UnexpectedInput, VisitError, ValueError) as error:
            message, local_line = _error_location(error, config)
            line = min(line + local_line - 1, len(source_lines))
            return [], f"p{index + 1}, line {line}: {message}\n{source_lines[line - 1].rstrip()}"
        if not parsed.infinite_rounds and not parsed.specific_rounds:
            return [], f"p{index + 1}, line {line}: No executable rounds."
        parsed_texts.add(config)

    return [sections.get(index, default_config) for index in range(client_count)], None
