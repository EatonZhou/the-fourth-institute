"""Reader admission and durable recipes. Also loaded by the offline Reader build."""

import json
from dataclasses import dataclass


class TranslationConfigurationUnavailable(RuntimeError):
    pass


@dataclass(frozen=True)
class Step:
    engine: str
    # Nested settings and task suffixes are part of the stored descriptor and
    # execution identity. Never derive either from a recipe's position.
    slot: str = ''
    suffix: str = ''
    resume_only: bool = False

    def settings(self, payload):
        config = payload['model']['settings']
        return config.get(self.slot) if self.slot else config


@dataclass(frozen=True)
class Recipe:
    mode: str
    version: str
    steps: tuple[Step, ...]
    directional: bool = True
    legacy_prompt: bool = False

    def __post_init__(self):
        # Phase names are persisted, so each must identify exactly one step.
        names = {step.engine for step in self.steps}
        if not self.steps or len(names) != len(self.steps) or 'new' in names:
            raise ValueError('translation recipe requires distinct phases')

    def resume(self, phase):
        if phase == 'new':
            return self.steps[0]
        for step in self.steps:
            if step.engine == phase:
                return step
        raise ValueError('translation phase outside admitted recipe')

    def following(self, step, rejection):
        if rejection:
            index = self.steps.index(step) + 1
            if index < len(self.steps) and not self.steps[index].resume_only:
                return self.steps[index]
        return None


RECIPE = 'reader-translation-google-flash-v2'
AUTO_RECIPE = 'reader-translation-google-deepseek-kimi-v5'
DIRECTION_RECIPE = 'reader-translation-flash-direction-v3'
DIRECTION_KIMI_RECIPE = 'reader-translation-moonshot-direction-v2'
KIMI_RECIPE = 'reader-translation-moonshot-v1'

_GOOGLE = Step('google')
_FLASH = Step('deepseek')
_MOONSHOT = Step('kimi')
_CHAIN = (_GOOGLE, _FLASH, Step('kimi', 'kimi_fallback', ':kimi-fallback'))

CURRENT = {
    recipe.mode: recipe
    for recipe in (
        Recipe('auto', AUTO_RECIPE, _CHAIN),
        Recipe('google', RECIPE, (_GOOGLE,), directional=False),
        Recipe('deepseek', DIRECTION_RECIPE, (_FLASH,)),
        Recipe('kimi', DIRECTION_KIMI_RECIPE, (_MOONSHOT,)),
    )
}

# Recover by the admitted mode AND prompt version. Old auto jobs may have a
# Kimi binding already, but never gain a new third request on recovery.
_LEGACY = 'reader-translation-google-flash-v1'
_OLD_CHAIN = (_GOOGLE, _FLASH, Step('kimi', 'kimi_fallback', ':kimi-fallback', resume_only=True))
HISTORY = {
    (recipe.mode, recipe.version): recipe
    for recipe in (
        Recipe('auto', _LEGACY, (_GOOGLE, _FLASH), directional=False, legacy_prompt=True),
        Recipe('deepseek', _LEGACY, (_FLASH,), directional=False, legacy_prompt=True),
        Recipe('google', _LEGACY, (_GOOGLE,), directional=False),
        Recipe('auto', RECIPE, (_GOOGLE, _FLASH), directional=False),
        Recipe('deepseek', RECIPE, (_FLASH,), directional=False),
        Recipe('kimi', KIMI_RECIPE, (_MOONSHOT,), directional=False),
        Recipe('auto', 'reader-translation-google-deepseek-kimi-v3', _OLD_CHAIN),
        Recipe('auto', 'reader-translation-google-deepseek-kimi-v4', _OLD_CHAIN),
    )
}


def failure_chain(value):
    if not value:
        return []
    try:
        chain = json.loads(value)
        if isinstance(chain, list):
            return chain
    except (ValueError, TypeError):
        pass
    # Pre-v5 rows recorded only the reason for the Flash -> Moonshot transition.
    return [{'source': _FLASH.engine, 'reason': str(value)}]


def admitted_recipe(payload, current):
    mode = payload['model']['model']
    version = payload['prompt']['version']
    if mode in current and current[mode].version == version:
        return current[mode]
    return HISTORY.get((mode, version))
