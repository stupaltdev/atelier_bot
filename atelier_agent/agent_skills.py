"""Agent skills: folders with a SKILL.md, advertised in the system prompt and loaded with the load_skill tool."""

import re
from dataclasses import dataclass
from pathlib import Path

BUNDLED_DIR = Path(__file__).parent / "skills"
NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")


@dataclass(frozen=True)
class Skill:
    name: str
    description: str
    path: Path


def skill_dirs(data_dir: str) -> tuple[str, ...]:
    """Bundled skills, then the owner's own in <data_dir>/skills. A later folder with the same name wins."""
    return tuple(str(d.resolve()) for d in (BUNDLED_DIR, Path(data_dir) / "skills") if d.is_dir())


_SKILL_CACHE: dict[tuple[str, ...], tuple[tuple, list[Skill]]] = {}


def _skills_signature(dirs: tuple[str, ...]) -> tuple:
    sig: list[tuple] = []
    for root in dirs:
        root_path = Path(root)
        try:
            root_mtime = root_path.stat().st_mtime_ns
        except OSError:
            continue
        entries: list[tuple[str, int, int]] = []
        try:
            for entry in sorted(root_path.iterdir()):
                if not NAME_RE.match(entry.name):
                    continue
                skill_md = entry / "SKILL.md"
                try:
                    st = skill_md.stat()
                except OSError:
                    continue
                entries.append((entry.name, st.st_mtime_ns, st.st_size))
        except OSError:
            continue
        sig.append((root, root_mtime, tuple(entries)))
    return tuple(sig)


def load_skills(dirs: tuple[str, ...]) -> list[Skill]:
    sig = _skills_signature(dirs)
    cached = _SKILL_CACHE.get(dirs)
    if cached is not None and cached[0] == sig:
        return list(cached[1])
    skills: dict[str, Skill] = {}
    for root in dirs:
        for entry in sorted(Path(root).iterdir()):
            skill_md = entry / "SKILL.md"
            if not (NAME_RE.match(entry.name) and skill_md.is_file()):
                continue
            meta = _frontmatter(skill_md.read_text(encoding="utf-8", errors="replace"))
            description = meta.get("description", "").strip()
            if meta.get("name", entry.name) != entry.name or not description:
                print(f"atelier agent: skipping skill {skill_md}: needs name: {entry.name} and a description")
                continue
            skills[entry.name] = Skill(entry.name, description, skill_md)
    loaded = sorted(skills.values(), key=lambda s: s.name)
    _SKILL_CACHE[dirs] = (sig, loaded)
    return list(loaded)


def skills_prompt(skills: list[Skill]) -> str:
    if not skills:
        return ""
    lines = [
        "## Skills",
        "",
        "Skills are extra instructions and reference files. When a message matches a skill's description, "
        "call `load_skill` with its name and follow what it says. Load the files it points to with "
        "`load_skill(name, file)`. Don't mention skills to people, just use them.",
        "",
        "<available_skills>",
    ]
    lines += [f'  <skill name="{s.name}">{s.description}</skill>' for s in skills]
    lines.append("</available_skills>")
    return "\n".join(lines)


def _frontmatter(text: str) -> dict[str, str]:
    """Flat `key: value` frontmatter between --- lines; values may be quoted. Enough for name and description."""
    match = re.match(r"^---\s*\n(.*?)\n---\s*(\n|$)", text, re.S)
    if not match:
        return {}
    meta = {}
    for line in match.group(1).splitlines():
        key, sep, value = line.partition(":")
        if sep and key.strip() and not line.startswith((" ", "\t")):
            value = value.strip()
            if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
                value = value[1:-1]
            meta[key.strip()] = value
    return meta

