"""User defaults, then repository instructions from least to most specific. Never scan siblings."""
from pathlib import Path


def project_dirs(workdir: Path) -> list[Path]:
    here = workdir.resolve()
    chain = [here]
    ancestors = (here, *here.parents)
    for index, directory in enumerate(ancestors):
        if (directory / '.git').exists():  # also a file in a linked worktree
            chain = list(reversed(ancestors[:index + 1]))
            break
    return chain


def for_workdir(home: Path, workdir: Path) -> str:
    sections = []
    seen: set[Path] = set()
    for directory in (home, *project_dirs(workdir)):
        for name in ('AGENTS.md', 'agents.md'):
            path = directory / name
            if path.is_file():
                if path.resolve() not in seen:
                    sections.append(f"# Instructions from the user ({path})\n\n" + path.read_text(encoding='utf-8').strip())
                    seen.add(path.resolve())
                break
    guidance = ("Follow the applicable AGENTS.md instructions. Repository files apply to their directory and "
                "descendants; more specific instructions take precedence. Before working in another directory, "
                "check for applicable AGENTS.md (or agents.md) files there and along its project path.")
    return '\n\n'.join([guidance, *sections])
