"""Local JavaScript dependency forms supported by Portal module delivery."""
import re


EDGE = re.compile(
    rb"""^(?:import|export)\s+(?:[^;'"\n]+?\s+from\s+)?["']((?:/static/|\./|\.\./)[^"']+)["']""",
    re.MULTILINE,
)
DYNAMIC = re.compile(rb"""\bimport\(\s*["'](/static/[^"']+)["']\s*\)""")


def module_edges(data: bytes) -> dict[str, list[str]]:
    return {
        'imports': [edge.decode() for edge in EDGE.findall(data)],
        'dynamic': [edge.decode() for edge in DYNAMIC.findall(data)],
    }
